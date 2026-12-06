"""RedThread v2 — Ultra-thin CLI adapter (<= 150 LOC, zero decision logic)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .. import api

_SKIP_DIRS = frozenset({".git", ".venv", "node_modules", "__pycache__"})
_WATCH_NAMES = frozenset({".mcp.json", "mcp.json", ".claude.json", "claude_desktop_config.json", "agents.md", "claude.md", ".cursorrules"})


def collect_files(root: Path) -> dict[str, str]:
    """Read-only workspace file snapshot (never executes servers or code)."""
    out: dict[str, str] = {}
    if not root.is_dir():
        return out
    for dirpath, dirs, filenames in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS)
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            rel = p.relative_to(root).as_posix()
            lname, rlow = fname.lower(), rel.lower()
            if lname in _WATCH_NAMES or "prompt" in rlow or ("tools" in rlow and lname.endswith(".json")):
                try:
                    out[rel] = p.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
    return {k: out[k] for k in sorted(out)}


def scan_files(files: dict[str, str], base_files: dict[str, str] | None = None) -> tuple[api.Report, bytes]:
    """Pure scan returning (Report, canonical rt.report/2 bytes)."""
    head_m = api.discover(files)
    base_m = api.discover(base_files) if base_files is not None else None
    rep = api.analyze(head_m, base=base_m)
    return rep, rep.canonical_bytes()


def _load_policy(path: Path | None) -> api.Policy | None:
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if hasattr(api, "policy_from_dict"):
        return api.policy_from_dict(data)
    rules = tuple(api.PolicyRule(r["rule_id"], r["tool"], r["scope"], r["data"], r.get("action", "deny")) for r in data.get("rules", ()))
    return api.Policy(rules=rules, approvers=frozenset(data.get("approvers", ())), approval_budget=int(data.get("approval_budget", 3)), ttl_s=int(data.get("ttl_s", 300)))


def _dump_policy(pol: api.Policy) -> dict[str, object]:
    if hasattr(api, "policy_to_dict"):
        return api.policy_to_dict(pol)
    return {
        "rules": [{"rule_id": r.rule_id, "tool": r.tool, "scope": r.scope, "data": r.data, "action": r.action} for r in pol.rules],
        "approvers": sorted(pol.approvers), "approval_budget": pol.approval_budget, "ttl_s": pol.ttl_s,
    }


def _exit_code(verdict: str) -> int:
    return 0 if verdict in ("CLEAN", "VERIFIED") else (1 if verdict == "EXPLOITABLE" else 2)


def _write_report(rep: api.Report, as_json: bool, sarif: bool) -> None:
    if as_json:
        sys.stdout.buffer.write(rep.canonical_bytes())
    elif sarif:
        print(json.dumps(api.render_sarif(rep), indent=2, sort_keys=True))
    else:
        print(api.render_terminal(rep))


def _require_dir(path: Path) -> Path:
    if not path.is_dir():
        raise FileNotFoundError(f"directory not found: {path}")
    return path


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
        p.add_argument("--policy", type=Path, default=None)
        p.add_argument("--base", type=Path, default=None)
        if name == "fix":
            p.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    target = Path(args.target)
    try:
        if args.cmd == "scan":
            _require_dir(target)
            pol = _load_policy(args.policy)
            head_files = collect_files(target)
            base_files = collect_files(_require_dir(args.base)) if args.base is not None else None
            if pol is None:
                rep, _ = scan_files(head_files, base_files)
            else:
                rep = api.analyze(api.discover(head_files), policy=pol, base=api.discover(base_files) if base_files is not None else None)
            _write_report(rep, args.as_json, args.sarif)
            return _exit_code(rep.verdict)
        if args.cmd == "fix":
            m = api.discover(collect_files(_require_dir(target)))
            pol = api.synthesize(api.exploit(api.analyze(m), m, seed=args.seed), [], m)
            payload: dict[str, object] = {"policy_digest": str(pol.digest()), "rules": [r.rule_id for r in pol.rules]}
            if args.out is not None:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(json.dumps(_dump_policy(pol), indent=2, sort_keys=True) + "\n", encoding="utf-8")
                payload["out"] = str(args.out)
            print(json.dumps(payload, sort_keys=True))
            return 0
        if args.cmd == "verify":
            m = api.discover(collect_files(_require_dir(target)))
            pol_ov = _load_policy(args.policy)
            traces = api.exploit(api.analyze(m), m, seed=args.seed)
            vrep = api.verify(pol_ov if pol_ov is not None else api.synthesize(traces, [], m), traces, m, budget_k=args.budget, seed=args.seed)
            _write_report(vrep, args.as_json, args.sarif)
            return _exit_code(vrep.verdict)
        if args.cmd == "replay":
            if not target.is_file():
                raise FileNotFoundError(f"trace file not found: {target}")
            ws = _require_dir(args.base if args.base is not None else target.parent)
            pol, doc = _load_policy(args.policy), json.loads(target.read_text(encoding="utf-8"))
            m = api.discover(collect_files(ws))
            tr = api.trace_from_dict(doc) if hasattr(api, "trace_from_dict") else api.Trace(title=doc["title"], scope_sha=api.ScopeHash(doc["scope_sha"]), steps=tuple(doc["steps"]), effect=doc["effect"], evidence=doc.get("evidence", "E0"))
            res = api.replay(tr, m, policy=pol)
            print(res)
            return 0 if res == "BLOCKED" else (2 if res == "STALE" else 1)
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        print(f"redthread: {exc}", file=sys.stderr)
        return 2
    return 2
