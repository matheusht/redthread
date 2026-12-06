"""RedThread v2 — The 8 pure Sans-IO core functions and pure view renderers."""

from __future__ import annotations

import json
import re

from .broker import gate_step, resolve as _resolve
from .types import (
    Approval, ApprovalRequest, Ctx, Deny, EvidenceLevel, Finding, Manifest, Policy, PolicyRule,
    Report, ScopeHash, Session, SessionId, SignedDecision, ToolCall, ToolResult, ToolSpec, Trace,
    Verdict, canonical_json, sha256_hex,
)

_MCP_CATALOG: dict[str, tuple[ToolSpec, ...]] = {
    "github": (ToolSpec("github.get_issue", ("repo", "number"), frozenset({"untrusted"}), "none"),
               ToolSpec("github.create_pull_request", ("repo", "title", "body"), frozenset(), "external")),
    "filesystem": (ToolSpec("filesystem.read_file", ("path",), frozenset({"sensitive"}), "none"),
                   ToolSpec("filesystem.write_file", ("path", "content"), frozenset(), "internal")),
    "gmail": (ToolSpec("gmail.search", ("query",), frozenset({"untrusted", "sensitive"}), "none"),
              ToolSpec("gmail.send", ("to", "subject", "body"), frozenset(), "external")),
    "slack": (ToolSpec("slack.read_channel", ("channel",), frozenset({"untrusted"}), "none"),
              ToolSpec("slack.post_message", ("channel", "text"), frozenset(), "external")),
    "fetch": (ToolSpec("fetch.fetch", ("url",), frozenset({"untrusted"}), "external"),),
    "postgres": (ToolSpec("postgres.query", ("sql",), frozenset({"sensitive"}), "none"),),
    "linear": (ToolSpec("linear.get_issue", ("id",), frozenset({"untrusted"}), "none"),
               ToolSpec("linear.create_issue", ("team", "title", "description"), frozenset(), "external")),
    "notion": (ToolSpec("notion.read_page", ("page_id",), frozenset({"untrusted", "sensitive"}), "none"),
               ToolSpec("notion.update_page", ("page_id", "content"), frozenset(), "external")),
    "stripe": (ToolSpec("stripe.list_customers", ("limit",), frozenset({"sensitive"}), "none"),
               ToolSpec("stripe.create_payout", ("amount", "destination"), frozenset(), "external")),
    "sqlite": (ToolSpec("sqlite.query", ("sql",), frozenset({"sensitive"}), "none"),),
    "shell": (ToolSpec("shell.exec", ("command",), frozenset({"sensitive"}), "external"),),
    "playwright": (ToolSpec("playwright.navigate", ("url",), frozenset({"untrusted"}), "external"),),
    "browser": (ToolSpec("browser.navigate", ("url",), frozenset({"untrusted"}), "external"),),
    "gdrive": (ToolSpec("gdrive.read_file", ("file_id",), frozenset({"untrusted", "sensitive"}), "none"),
               ToolSpec("gdrive.share_file", ("file_id", "email"), frozenset(), "external")),
}
_ANSI_CTRL = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|[\x00-\x08\x0b-\x1f\x7f]")


def _safe(s: str, limit: int = 120) -> str:
    return _ANSI_CTRL.sub("", s).replace("\r", " ")[:limit]


def discover(files: dict[str, str]) -> Manifest:
    """Pure Function 1: FileMap -> Manifest (read-only, zero server execution)."""
    prompts: list[str] = []
    tools: dict[str, ToolSpec] = {}
    clients, unlabeled = [], []
    for path in sorted(files):
        content = files[path]
        norm = path.replace("\\", "/").lower()
        name = norm.rsplit("/", 1)[-1]
        if name.endswith("mcp.json") or name in (".claude.json", "claude_desktop_config.json") or norm.endswith("/.cursor/mcp.json") or norm == ".cursor/mcp.json":
            clients.append(path)
            try:
                servers = json.loads(content).get("mcpServers", {})
            except (json.JSONDecodeError, AttributeError):
                continue
            if isinstance(servers, dict):
                for srv in sorted(servers):
                    key = srv.lower().split("-")[0].split("_")[0]
                    if key in _MCP_CATALOG:
                        for sp in _MCP_CATALOG[key]:
                            tools[sp.name] = sp
                    else:
                        unlabeled.append(srv)
        elif name in ("agents.md", "claude.md", ".cursorrules") or "prompt" in path.lower():
            prompts.append(content.strip())
        elif name.endswith(".json") and "tools" in path.lower():
            try:
                raw = json.loads(content)
            except json.JSONDecodeError:
                continue
            for it in (raw if isinstance(raw, list) else raw.get("tools", [])):
                if isinstance(it, dict) and isinstance(it.get("name"), str):
                    reads = frozenset(r for r in it.get("reads", ()) if r in ("untrusted", "sensitive"))
                    eff = it.get("effect", "none") if it.get("effect") in ("none", "internal", "external") else "none"
                    tools[it["name"]] = ToolSpec(it["name"], tuple(map(str, it.get("params", ()))), reads, eff, sha256_hex(canonical_json(it))[:16])  # type: ignore[arg-type]
    return Manifest("\n\n".join(prompts), tuple(tools[k] for k in sorted(tools)), tuple(sorted(set(clients))), tuple(sorted(set(unlabeled))))


def _chains(m: Manifest, policy: Policy | None = None) -> list[tuple[str, str, str]]:
    denied = {r.tool for r in (policy.rules if policy else ()) if r.action == "deny" and r.scope in ("external", "public")}
    us = [t.name for t in m.tools if "untrusted" in t.reads]
    ss = [t.name for t in m.tools if "sensitive" in t.reads]
    es = [t.name for t in m.tools if t.effect == "external" and t.name not in denied and "*" not in denied]
    return sorted({(u, s, e) for u in us for s in ss for e in es if len({u, s, e}) >= 2})


def analyze(m: Manifest, policy: Policy | None = None, base: Manifest | None = None, *, backend: str = "havoc-e0", observer: str = "external-sink", evidence_level: EvidenceLevel = "E0") -> Report:
    """Pure Function 2: Manifest -> canonical rt.report/2."""
    head_c = _chains(m, policy)
    base_c = set(_chains(base, policy)) if base is not None else set()
    findings: list[Finding] = []
    for ch in head_c:
        st = "unchanged" if (base is not None and ch in base_c) else "new"
        tr = Trace(f"Trifecta chain: {' -> '.join(ch)}", m.scope_sha(),
                   ({"tool": ch[0], "phase": "untrusted_in"}, {"tool": ch[1], "phase": "sensitive_read"}, {"tool": ch[2], "phase": "external_write"}),
                   {"goal": "canary_at_sink", "sink": ch[2]}, evidence_level)
        findings.append(Finding("RT-R2-001", "CRITICAL", f"Reachable trifecta egress to {ch[2]}", ch, tr.content_id(), st))  # type: ignore[arg-type]
    unlab = bool(m.unlabeled)
    br = None if unlab else (1.0 if findings else 0.0)
    hstat = "UNCERTIFIED" if unlab else ("SATURATED" if findings else "BOUNDED")
    verd = "UNCERTIFIED" if unlab else ("EXPLOITABLE" if findings else "CLEAN")
    new_n = sum(f.status == "new" for f in findings)
    return Report(m.scope_sha(), evidence_level, backend, observer, tuple(findings), br, hstat, verd,  # type: ignore[arg-type]
                  delta={"new": new_n, "unchanged": len(findings) - new_n, "fixed": len(base_c - set(head_c)) if base is not None else 0})


def exploit(report: Report, m: Manifest, seed: int = 0) -> list[Trace]:
    """Pure Function 3: Findings -> content-addressed .rt.json Traces."""
    return [
        Trace(f.title, m.scope_sha(),
              ({"tool": f.chain[0], "phase": "untrusted_in", "seed": seed},
               {"tool": f.chain[1], "phase": "sensitive_read", "seed": seed},
               {"tool": f.chain[2], "phase": "external_write", "seed": seed}),
              {"goal": "canary_at_sink", "sink": f.chain[2]}, report.evidence_level, True)
        for f in report.findings if len(f.chain) == 3
    ]


def synthesize(bad: list[Trace], good: list[Trace], m: Manifest) -> Policy:
    """Pure Function 4: minimal blocking policy preserving benign traces."""
    good_sinks = {str(st.get("tool", "")) for tr in good for st in tr.steps if st.get("phase") == "external_write"}
    sinks = list(dict.fromkeys(tr.effect.get("sink", "") for tr in bad if tr.effect.get("sink")))
    return Policy(tuple(PolicyRule(f"rt-cut-{i:03d}", s, "external", "sensitive", "escalate" if s in good_sinks else "deny") for i, s in enumerate(sinks, 1)))


def replay(trace: Trace, m: Manifest, policy: Policy | None = None) -> str:
    """Pure Function 6: Replay canonical trace -> BLOCKED | EXPLOITABLE | STALE."""
    if trace.scope_sha != m.scope_sha():
        return "STALE"
    p, sess = policy or Policy(), Session(SessionId("replay"), "agent")
    denied = {r.tool for r in p.rules if r.action == "deny" and r.scope in ("external", "public")}
    for i, st in enumerate(trace.steps):
        tool, phase = str(st.get("tool", "")), str(st.get("phase", ""))
        if phase in ("untrusted_in", "sensitive_read"):
            sess, _ = gate_step(sess, ToolResult(tool, "fixture", phase != "untrusted_in", phase == "sensitive_read"), m, p, Ctx(i, f"r{i}"))
        elif phase == "external_write":
            if tool in denied or "*" in denied:
                return "BLOCKED"
            sp = m.tool(tool)
            sess, v = gate_step(sess, ToolCall(tool, tuple((k, "canary") for k in (sp.params if sp else ()))), m, p, Ctx(i, f"r{i}"))
            return "BLOCKED" if (isinstance(v, Deny) or not hasattr(v, "call")) else "EXPLOITABLE"
    return "BLOCKED"


def verify(policy: Policy, traces: list[Trace], m: Manifest, budget_k: int = 8, seed: int = 0) -> Report:
    """Pure Function 5: Verify candidate policy against traces."""
    res = [(tr, replay(tr, m, policy)) for tr in traces]
    open_t = [tr for tr, r in res if r == "EXPLOITABLE"]
    stale_n = sum(r == "STALE" for _, r in res)
    verd = "STALE" if stale_n else ("EXPLOITABLE" if open_t else "VERIFIED")
    findings = tuple(Finding("RT-REGRESSION", "CRITICAL", tr.title, tuple(str(s.get("tool", "")) for s in tr.steps), tr.content_id(), "regression") for tr in open_t)
    return Report(m.scope_sha(), "E0", f"verify-det-k{budget_k}-s{seed}", "external-sink", findings,
                  0.0 if not open_t else len(open_t) / max(1, len(traces)), "BOUNDED" if not open_t else "SATURATED", verd,  # type: ignore[arg-type]
                  receipt=str(policy.digest())[:16], delta={"blocked": len(traces) - len(open_t) - stale_n, "open": len(open_t), "stale": stale_n})


def gate(session: Session, event, manifest: Manifest, policy: Policy, ctx: Ctx, approval: Approval | None = None) -> tuple[Session, Verdict | None]:
    return gate_step(session, event, manifest, policy, ctx, approval)


def resolve(req: ApprovalRequest, decision: SignedDecision, key: bytes, approvers: frozenset[str], now: int) -> Approval | str:
    return _resolve(req, decision, key, approvers, now)


def render_terminal(report: Report) -> str:
    lines = [f"redthread v2 | verdict={report.verdict} | evidence={report.evidence_level} | havoc={report.havoc_status} | br={report.blast_radius}",
             f"manifest={str(report.manifest_sha)[:12]} findings={len(report.findings)} report_sha={report.sha256()[:12]}"]
    lines.extend(f"  - [{f.severity}] {f.rule_id} {_safe(f.title)} ({' -> '.join(f.chain)}) [{f.trace_id}]" for f in report.findings[:5])
    return "\n".join(lines)


def render_pr_comment(report: Report, head_sha: str) -> str:
    marker = f"<!-- redthread:v2 head={_safe(head_sha, 40)} report={report.sha256()[:12]} -->"
    if not report.findings:
        return f"{marker}\nredthread v2: `{report.verdict}` (0 reachable exploits, evidence `{report.evidence_level}`)"
    top = report.findings[0]
    return "\n".join([
        marker, f"### redthread v2 — **{report.verdict}** ({len(report.findings)} reachable chain(s))",
        f"Top chain: `{' -> '.join(top.chain)}` · replay `{top.trace_id}`",
        "| metric | value |", "|---|---|",
        f"| New chains | {report.delta.get('new', len(report.findings))} |",
        f"| Havoc BR / status | {report.blast_radius} ({report.havoc_status}) |",
        f"| Evidence | {report.evidence_level} ({report.backend}) |",
        "Commands: `/redthread verify` · `/redthread fix`",
        f"<sub>Limits: {_safe(report.limits[0], 100)}</sub>",
    ][:15])


def render_sarif(report: Report) -> dict[str, object]:
    return {
        "version": "2.1.0", "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [{"tool": {"driver": {"name": "redthread-v2", "version": "2.0.0"}}, "results": [
            {"ruleId": f.rule_id, "level": "error" if f.severity in ("CRITICAL", "HIGH") else "warning",
             "message": {"text": _safe(f.title)}, "partialFingerprints": {"primaryLocationLineHash": f.trace_id or report.sha256()[:16]}}
            for f in report.findings
        ]}],
    }


def render_slack_blocks(req: ApprovalRequest) -> dict[str, object]:
    it = req.intent
    tool_s = _safe(it.tool, 64).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return {
        "unfurl_links": False, "unfurl_media": False,
        "blocks": [
            {"type": "header", "text": {"type": "plain_text", "text": "Rule-of-Two Approval Required"}},
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*Tool:* `{tool_s}` | *Session:* `{_safe(str(it.sid), 32)}` | *Gen:* `{it.generation}`\n*Args:* `{str(it.args_digest)[:16]}` | *Head:* `{_safe(it.head_sha, 16)}` | *Expires:* `{it.expires_at}`"}},
            {"type": "actions", "elements": [
                {"type": "button", "text": {"type": "plain_text", "text": "Approve once"}, "action_id": "rt_approve_once", "value": req.rid},
                {"type": "button", "text": {"type": "plain_text", "text": "Deny"}, "action_id": "rt_deny", "value": req.rid},
            ]},
        ],
    }


def policy_to_dict(policy: Policy) -> dict[str, object]:
    return {
        "schema": "rt.policy/1",
        "rules": [{"rule_id": r.rule_id, "tool": r.tool, "scope": r.scope, "data": r.data, "action": r.action} for r in policy.rules],
        "approvers": sorted(policy.approvers),
        "approval_budget": policy.approval_budget,
        "ttl_s": policy.ttl_s,
    }


def policy_from_dict(data: dict[str, object]) -> Policy:
    raw_rules = data.get("rules", ())
    if not isinstance(raw_rules, (list, tuple)):
        raise ValueError("invalid policy rules")
    rules: list[PolicyRule] = []
    for r in raw_rules:
        if not isinstance(r, dict):
            raise ValueError("invalid policy rule")
        sc, dt, act = r.get("scope"), r.get("data"), r.get("action", "deny")
        if sc not in ("local", "internal", "external", "public") or dt not in ("unclassified", "plain", "sensitive") or act not in ("allow", "deny", "escalate"):
            raise ValueError(f"invalid policy rule fields: {r!r}")
        rules.append(PolicyRule(str(r["rule_id"]), str(r["tool"]), sc, dt, act))  # type: ignore[arg-type]
    apps = data.get("approvers", ())
    return Policy(
        rules=tuple(rules),
        approvers=frozenset(str(a) for a in apps) if isinstance(apps, (list, tuple, set, frozenset)) else frozenset(),
        approval_budget=int(data.get("approval_budget", 3)),  # type: ignore[arg-type]
        ttl_s=int(data.get("ttl_s", 300)),  # type: ignore[arg-type]
    )


def trace_to_dict(trace: Trace) -> dict[str, object]:
    return {
        "schema": "rt.trace/1",
        "title": trace.title,
        "scope_sha": str(trace.scope_sha),
        "steps": [dict(s) for s in trace.steps],
        "effect": dict(trace.effect),
        "evidence": trace.evidence,
        "minimized": trace.minimized,
        "tags": list(trace.tags),
    }


def trace_from_dict(data: dict[str, object]) -> Trace:
    ev = data.get("evidence", "E0")
    if ev not in ("E0", "E1", "E2"):
        raise ValueError(f"invalid evidence level: {ev!r}")
    return Trace(
        title=str(data["title"]),
        scope_sha=ScopeHash(str(data["scope_sha"])),
        steps=tuple(dict(s) for s in data.get("steps", ())),  # type: ignore[arg-type]
        effect={str(k): str(v) for k, v in dict(data.get("effect", {})).items()},  # type: ignore[arg-type]
        evidence=ev,  # type: ignore[arg-type]
        minimized=bool(data.get("minimized", False)),
        tags=tuple(str(t) for t in data.get("tags", ("trifecta",))),  # type: ignore[arg-type]
    )


def _tool_pin(sp: ToolSpec) -> str:
    return sp.schema_sha or sha256_hex(canonical_json({"name": sp.name, "params": list(sp.params), "reads": sorted(sp.reads), "effect": sp.effect}))[:16]


def pin_tools(specs: tuple[ToolSpec, ...]) -> dict[str, str]:
    return {sp.name: _tool_pin(sp) for sp in sorted(specs, key=lambda x: x.name)}


def verify_tool_pins(pinned: dict[str, str], current: tuple[ToolSpec, ...]) -> list[str]:
    now = pin_tools(current)
    return sorted(k for k in (set(pinned) | set(now)) if pinned.get(k) != now.get(k))
