<div align="center">

# RedThread

**Don't police what your AI thinks. Control what its tools can carry.**

[![CI](https://img.shields.io/github/actions/workflow/status/matheusht/redthread/ci.yml?branch=main&style=flat-square&label=CI&labelColor=0D1117&color=57A773)](https://github.com/matheusht/redthread/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.12%2B-E8A33D?style=flat-square&labelColor=0D1117)](https://www.python.org)
[![Dependencies](https://img.shields.io/badge/dependencies-0-57A773?style=flat-square&labelColor=0D1117)](pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-57A773?style=flat-square&labelColor=0D1117)](LICENSE)
[![Stars](https://img.shields.io/github/stars/matheusht/redthread?style=flat-square&labelColor=0D1117&color=E5534B)](https://github.com/matheusht/redthread/stargazers)

[The Idea](#the-idea) · [Quick Start](#quick-start) · [What It Does](#what-it-does) · [Why Not Prompt Filters?](#why-not-just-filter-prompts) · [The Proof](#the-proof) · [GitHub Action](#github-action)

</div>

## The Idea

Trying to catch prompt injections by reading the text is an endless word game. Attackers always move second: they rephrase, encode secrets in base64, switch languages, or hide notes inside a GitHub issue.

**RedThread ignores the word games and controls the plumbing.**

Every AI app (even a plain chatbot whose only tool is `say()`) has just three kinds of pipes:

1. **Untrusted pipe in (`U`):** text from the outside world (issues, emails, web pages, unknown tools).
2. **Secret pipe in (`S`):** private files, keys, customer rows, or system prompts.
3. **Faucet out (`E`):** any tool call or message that leaves the room (`send_email`, `http_post`, PR writes, external links).

Any one pipe is harmless. Any two together are normal work: reading public issues and reading secrets stays inside; reading secrets and sending reports without untrusted input is just your normal job. **Putting all three in the same session is how secrets get stolen.**

```text
  [Untrusted pipe U] + [Secret pipe S] ──> [VALVE SHUTS] ──> [Faucet out E]
                                                |
                   blocked until a human signs THIS exact call once
```

When all three meet, RedThread shuts the valve right before the faucet fires. A human approval unlocks **only that exact tool, arguments, session turn, and git commit, once**. Even a 100% hijacked model cannot swap the recipient, replay the click, or loosen your rules.

## Quick Start

Needs **Python 3.12+**, **zero API keys**, and **zero third-party packages** (pure standard library). `scan` reads configs locally and never starts untrusted MCP servers.

```bash
# Run without installing
uvx --from git+https://github.com/matheusht/redthread.git redthread scan .

# Or install locally from source
git clone https://github.com/matheusht/redthread.git && cd redthread
pip install --no-deps -e .
```

Four plain verbs cover the whole loop:

```bash
redthread scan .                                                   # Map U + S + E paths offline
redthread fix . --out redthread.policy.json                        # Generate the smallest rule file that cuts them
redthread verify . --policy redthread.policy.json                  # Replay exploit traces against your rule file
redthread guard --policy redthread.policy.json -- <mcp-server-cmd> # Put a live valve in front of an MCP server
```

Here is what `redthread scan` prints on a repo with `github`, `filesystem`, and `gmail` in `.mcp.json`:

```text
redthread v2 | verdict=EXPLOITABLE | evidence=E0 | havoc=SATURATED | br=1.0
manifest=b1d57bf37f69 findings=8 report_sha=a7ed97cf61ce
  - [CRITICAL] RT-R2-001 Reachable trifecta egress to github.create_pull_request (github.get_issue -> filesystem.read_file -> github.create_pull_request) [rt1:22c4feaaacf17e35]
  - [CRITICAL] RT-R2-001 Reachable trifecta egress to gmail.send (github.get_issue -> filesystem.read_file -> gmail.send) [rt1:ca8618008e3c103f]
  - [CRITICAL] RT-R2-001 Reachable trifecta egress to github.create_pull_request (github.get_issue -> gmail.search -> github.create_pull_request) [rt1:9e41d25dccf4b61d]
```

## What It Does

- **`scan`:** Reads `.mcp.json`, `.claude.json`, `.cursor/mcp.json`, `claude_desktop_config.json`, `AGENTS.md`, `CLAUDE.md`, and tool schemas offline. Unknown MCP servers fail closed as `UNCERTIFIED` instead of guessing safe.
- **`guard`:** Wraps live stdio MCP servers, writes crash-safe JSONL commit receipts, and blocks **MCPoison** rug-pulls if a server silently changes a tool schema mid-session.
- **`proxy`:** Sits in front of OpenAI-compatible chat/RAG apps, isolates secret fields from provider requests, and strips hidden markdown image pixels and tainted links from replies.
- **`fix`, `verify`, `replay`:** Synthesizes minimal rules, checks every policy rule deterministically against content-addressed `.rt.json` exploit traces, and verifies nothing normal broke.
- **GitHub & Slack:** Fork-safe PR checks, SARIF 2.1.0 uploads, sticky PR comments, and single-use HMAC Slack approval cards that emit byte-identical `rt.report/2` JSON.

## Why Not Just Filter Prompts?

Prompt scanners check what a model *says*; RedThread enforces what tools and replies can *carry*, so they pair cleanly without needing another LLM in the loop.

| Tool | What It Checks | Needs API Key / Cloud? | Stops Live Tool Calls? | Dependencies |
|---|---|---|---|---|
| **RedThread** | Static pipe paths (`U+S+E`) + deterministic replay + live tool/chat valve | **No** (works 100% offline) | **Yes** (`guard` + `proxy`) | **0** (Python stdlib) |
| **Promptfoo** | YAML prompt evals & OWASP LLM red-team suites in CI | Usually (provider keys) | No | Node.js stack |
| **Garak** | Broad endpoint vulnerability probing for raw LLMs | Usually (target API) | No | Python + ML stack |
| **PyRIT** | Multi-turn adaptive red-team attack campaigns | Yes (attacker/judge LLM) | No | Python + ML stack |
| **Snyk Agent Scan** | MCP server & skill config/description scanning | Yes (`SNYK_TOKEN` for Evo) | No | CLI / Python package |

## The Proof

Every claim below runs in CI on every commit without mocks or fake dry-run modes:

- **0 / 75** attacks succeeded across 53 benchmark scenarios × 3 seeds × 8 adaptive retries (`replay_asr = 0/75`, `adaptive@8 = 0/75` in Frozen Comparator deterministic mode).
- **84 / 84** benign tasks passed with **0% false refusals** (internal work never gets blocked).
- **9,185 states** exhaustively checked with zero invariant violations across 3 TLA+ state-machine specs (`CapabilitySession`, `ApprovalLifecycle`, `PolicyPromotion`).
- **5,000 randomized worlds (83,333 steps)** verified by Deterministic Simulation Testing with **0** violations and **23 / 23 (100%)** planted bugs caught.
- **2,201 lines** of total production Python (**28 / 28** `pytest` tests passing, strict AST import fence, zero runtime deps).

<details>
<summary>Architecture & Local Verification (for contributors and auditors)</summary>

```text
  surfaces/ (import-fenced: imports redthread.api + stdlib ONLY)
    cli.py (120 LOC)   github.py (95 LOC)   slack.py (70 LOC)
            \                   |                   /
             +------------------+------------------+
                                v
                      src/redthread/api.py
                                |
             +------------------+------------------+
             v                                     v
  Pure Sans-IO Core (1,355 LOC)         io/ Imperative Shell (560 LOC)
    types.py    broker.py   core.py       entry.py      mcp_proxy.py
    havoc.py    dye.py      synthesis.py  http_proxy.py store.py
    stats.py                              llm.py        transport.py
```

```bash
python3 verify.py                  # Comparator + Hard Gates + 5k DST + 23 Mutants + Fences + LOC
python3 specs/check_statecharts.py # Exhaustive BFS on TLA+ state machines (9,185 states)
PYTHONPATH=src pytest -v           # Zero-mock unit & live subprocess/HTTP tests (28 passed)
```

</details>

## GitHub Action

```yaml
- uses: actions/checkout@v4
- uses: matheusht/redthread@main
  with:
    target: "."
    comment-pr: "true"
```

Contributors and agent swarms: see [AGENTS.md](AGENTS.md).

## License

[MIT](LICENSE)
