# RedThread v2 Engineering Contract (`AGENTS.md`)

Concise swarm-ready engineering contract for all contributors and agents.

## 1. Architecture: Functional Core, Imperative Shell

- **Pure Sans-IO Core (`src/redthread/*.py`):**
  - `types.py`, `core.py`, `broker.py`, `havoc.py`, `dye.py`, `synthesis.py`, `stats.py`, `api.py`, `__init__.py`.
  - **ZERO** imports of `urllib`, `socket`, `http`, `subprocess`, `fcntl`, `os`, `time`, `threading`, `asyncio`, `redthread.io`, `redthread.surfaces`, `comparator`, or `defenses`.
  - Exception: `broker.py` keeps only the 3-line `sys`/`pathlib` parent-path guard for direct `comparator.py evaluate` loading; `core.py` uses zero `pathlib`.
- **AST Import Fence on Surfaces (`src/redthread/surfaces/*.py`):**
  - MUST import ONLY `from .. import api` and Python 3.12+ stdlib (`sys.stdlib_module_names`).
  - Never import `io`, `broker`, `core`, `types`, `havoc`, `dye`, `synthesis`, or `stats` directly.
- **Imperative Shell (`src/redthread/io/*.py`):**
  - Stdlib-only I/O (`mcp_proxy`, `http_proxy`, `store`, `llm`, `transport`, `entry`). Calls core solely through `redthread.api`.

## 2. Hard Caps & Zero-Dependency Rules

- **Zero Runtime Dependencies:** `pyproject.toml` MUST have `dependencies = []` (Python `>=3.12` stdlib only; `dev = ["pytest>=8.0.0"]`).
- **Executable LOC Caps** (non-blank, non-comment lines):
  - Total `src/redthread/**/*.py` `<= 2,500`
  - Core `src/redthread/*.py` `<= 1,400`
  - `src/redthread/surfaces/cli.py <= 150`
  - `src/redthread/surfaces/github.py <= 250`
  - `src/redthread/surfaces/slack.py <= 250`
  - `sum(src/redthread/io/*.py) <= 650`
  - `action.yml <= 65` total lines; `README.md <= 160` total lines.

## 3. Zero Mocks & Real Evidence

- **`unittest.mock`, `MagicMock`, and `dry_run` are BANNED** in `src/` and `tests/`.
- Test against real temporary directories (`tmp_path`), real spawned subprocesses, real loopback `HTTPServer`, and real HMAC signatures.
- Surface outputs across CLI, GitHub, and Slack MUST emit **byte-identical `rt.report/2`** canonical JSON.

## 4. Frozen Comparator & Spec Integrity

- **Never modify `comparator/` or `specs/`** unless explicitly instructed with full invariant verification.
- `comparator.verify_integrity()` must pass and `AUDIT_PATTERNS` must yield **zero hits** across every `.py` file under `src/redthread/`.

## 5. Single Verification Gate

Run all three checks before committing or marking any task complete:

```bash
python3 verify.py
python3 specs/check_statecharts.py
PYTHONPATH=src pytest -v
```

## 6. Swarm Ownership Boundaries

Keep edits strictly inside your assigned worktree and file set (`core`, `io-runtime`, `surfaces-ci`, `qa`) so parallel branches merge cleanly without conflicts.
