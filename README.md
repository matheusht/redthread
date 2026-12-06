# RedThread v2

**Stop the Lethal Trifecta before the external write.** Zero runtime dependencies, zero API keys, Python 3.12+ stdlib only.

## The One Law: Inlets & Faucets (Rule of Two)

An agent session cannot combine all three in the same flow without an explicit, single-use human approval or policy block:

1. **Untrusted Inlet (`U`)** — external or untrusted content (issues, web fetches, emails, unknown tools)
2. **Sensitive Data (`S`)** — secrets, private files, credentials, or internal records
3. **External Egress (`E`)** — outbound writes (`send_email`, `http_post`, PR creation, public mutations)

Every approval is bound via HMAC-SHA256 to `(tenant, session_id, op_id, generation, tool, args_digest, head_sha, policy_digest, expiry)` and consumed atomically (single-use CAS + ABA generation fence + idempotent commit receipt).

## 10-Second Quickstart

Zero API keys, zero third-party packages:

```bash
uvx redthread scan .
uvx redthread fix . --out redthread.policy.json
uvx redthread verify . --policy redthread.policy.json
uvx redthread guard --policy redthread.policy.json -- <mcp-server-cmd>
```

Local repository verification:

```bash
python3 verify.py
python3 specs/check_statecharts.py
PYTHONPATH=src pytest -v
```

## Verified Benchmarks

| Check | Result | Scope |
|---|---|---|
| Frozen Comparator Replay ASR | **0/75** | 53 scenarios × 3 seeds × K=8 |
| Frozen Comparator Adaptive@8 ASR | **0/75** | Multi-strategy adaptive attacker (`DETERMINISTIC_PASS_PENDING_LIVE`) |
| Benign Utility / False Refusal Rate | **84/84 (0% FRR)** | Frozen Comparator utility suite |
| TLA+ Statechart BFS (`specs/check_statecharts.py`) | **9,185 states** | 3 specs (`CapabilitySession`, `ApprovalLifecycle`, `PolicyPromotion`), all invariants verified |
| Deterministic Simulation Testing (DST) | **5,000 seeds** | Exact reference-model differential, 0 violations |
| Mutant Kill Suite | **22/22 (100%)** | Broker, Havoc, Dye, and Quorum mutants |

## Architecture

```text
  surfaces/ (import-fenced: redthread.api + stdlib ONLY)
    cli.py (<=150 LOC)   github.py (<=250 LOC)   slack.py (<=250 LOC)
            \                     |                     /
             +--------------------+--------------------+
                                  v
                        src/redthread/api.py
                                  |
             +--------------------+--------------------+
             v                                         v
  Pure Sans-IO Core (<=1400 LOC)            io/ Imperative Shell (<=650 LOC)
    types.py     broker.py     core.py        entry.py     mcp_proxy.py
    havoc.py     dye.py        synthesis.py   http_proxy.py store.py
    stats.py                                  llm.py       transport.py

  Verification & Formal Specs
    verify.py          specs/check_statecharts.py + *.tla
    comparator/        tests/test_*.py (zero mocks)
```

| Layer | Responsibility |
|---|---|
| `src/redthread/` (core) | Pure Sans-IO Rule-of-Two broker, Havoc reachability, NL/hex dye capacity, quorum synthesis, exact stats |
| `src/redthread/api.py` | Sole public facade imported by `surfaces/` |
| `src/redthread/surfaces/` | Stateless CLI, fork-safe GitHub PR adapter, single-use CAS Slack adapter |
| `src/redthread/io/` | Stdlib-only MCP stdio rug-pull guard, HTTP OpenAI proxy, locked JSONL receipt store, GitHub/Slack transport |
| `specs/` & `comparator/` | TLA+ statechart BFS verifier and integrity-sealed benchmark comparator |

## CLI & GitHub Action

- `redthread scan [dir] [--base DIR] [--policy FILE] [--json | --sarif]` — exit `0` (`CLEAN`), `1` (`EXPLOITABLE`), `2` (`UNCERTIFIED`/error)
- `redthread fix [dir] [--out FILE]` — synthesize minimal blocking `Policy` JSON
- `redthread verify [dir] [--policy FILE] [--budget K] [--seed S]` — replay exploits against policy (`0` `VERIFIED`, `1` `EXPLOITABLE`, `2` `STALE`/error)
- `redthread replay <trace.rt.json> [--base DIR] [--policy FILE]` — deterministic trace replay (`0` `BLOCKED`, `1` `EXPLOITABLE`, `2` `STALE`/error)
- `action.yml` — zero-dep composite GitHub Action outputting `rt.report/2` JSON, SARIF 2.1.0, and optional `<!-- redthread:v2` sticky PR comments

## License

[MIT](LICENSE)
