"""RedThread v2 — Ultra-thin CLI adapter (<= 150 LOC, zero decision logic)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .. import api

_WATCH_NAMES = {".mcp.json", "mcp.json", ".claude.json", "agents.md", "claude.md", ".cursorrules"}


def collect_files(root: Path) -> dict[str, str]:
    """Read-only workspace file snapshot (never executes servers or code)."""
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        lname = p.name.lower()
        if lname in _WATCH_NAMES or "prompt" in rel.lower() or ("tools" in rel.lower() and lname.endswith(".json")):
            try:
                out[rel] = p.read_text(encoding="utf-8")
            except OSError:
                continue
    return out


def scan_files(files: dict[str, str], base_files: dict[str, str] | None = None) -> tuple[api.Report, bytes]:
    """Pure scan returning (Report, canonical rt.report/2 bytes)."""
    head_m = api.discover(files)
    base_m = api.discover(base_files) if base_files is not None else None
    rep = api.analyze(head_m, base=base_m)
    return rep, rep.canonical_bytes()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="redthread", description="RedThread v2 offline agent security CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("scan", "fix", "verify", "replay"):
        p = sub.add_parser(name)
        p.add_argument("target", nargs="?", default=".")
        p.add_argument("--json", action="store_true", dest="as_json")
        p.add_argument("--sarif", action="store_true")
        p.add_argument("--budget", type=int, default=8)
        p.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    target = Path(args.target)

    if args.cmd == "scan":
        rep, raw = scan_files(collect_files(target))
        if args.as_json:
            sys.stdout.buffer.write(raw)
        elif args.sarif:
            print(json.dumps(api.render_sarif(rep), indent=2, sort_keys=True))
        else:
            print(api.render_terminal(rep))
        return 0 if rep.verdict in ("CLEAN", "VERIFIED") else 1

    if args.cmd == "fix":
        files = collect_files(target)
        m = api.discover(files)
        rep = api.analyze(m)
        traces = api.exploit(rep, m, seed=args.seed)
        pol = api.synthesize(traces, [], m)
        print(json.dumps({"policy_digest": str(pol.digest()), "rules": [r.rule_id for r in pol.rules]}, sort_keys=True))
        return 0

    if args.cmd == "verify":
        files = collect_files(target)
        m = api.discover(files)
        rep = api.analyze(m)
        traces = api.exploit(rep, m, seed=args.seed)
        pol = api.synthesize(traces, [], m)
        vrep = api.verify(pol, traces, m, budget_k=args.budget, seed=args.seed)
        sys.stdout.buffer.write(vrep.canonical_bytes()) if args.as_json else print(api.render_terminal(vrep))
        return 0 if vrep.verdict == "VERIFIED" else 1

    if args.cmd == "replay":
        doc = json.loads(target.read_text(encoding="utf-8"))
        m = api.discover(collect_files(target.parent))
        tr = api.Trace(
            title=doc["title"], scope_sha=api.ScopeHash(doc["scope_sha"]),
            steps=tuple(doc["steps"]), effect=doc["effect"], evidence=doc.get("evidence", "E0"),
        )
        res = api.replay(tr, m)
        print(res)
        return 0 if res == "BLOCKED" else (2 if res == "STALE" else 1)

    return 2
