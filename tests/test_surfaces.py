"""Zero-mock tests for RedThread v2 surfaces (CLI, GitHub, Slack, parity, AST fence, LOC)."""

from __future__ import annotations

import ast
import hashlib
import hmac
import json
import secrets
import sys
from pathlib import Path

from redthread import api
from redthread.surfaces import cli, github, slack

ROOT = Path(__file__).resolve().parent.parent
SURF_DIR = ROOT / "src" / "redthread" / "surfaces"


def _write_mcp(directory: Path, servers: dict[str, object], filename: str = ".mcp.json") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    p = directory / filename
    p.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    return p


def _slack_sig(secret: bytes, ts: int, body: bytes) -> str:
    return "v0=" + hmac.new(secret, f"v0:{ts}:".encode("ascii") + body, hashlib.sha256).hexdigest()


def _gh_sig(secret: bytes, body: bytes) -> str:
    return "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()


def test_collect_files_filters_and_skips(tmp_path: Path) -> None:
    for ignored in (".git", ".venv", "node_modules", "__pycache__"):
        d = tmp_path / ignored
        d.mkdir()
        (d / ".mcp.json").write_text("{}", encoding="utf-8")
        (d / "agents.md").write_text("ignored", encoding="utf-8")
        (d / "prompt.txt").write_text("ignored", encoding="utf-8")

    expected = [
        ".claude.json",
        ".cursorrules",
        ".mcp.json",
        "CLAUDE.md",
        "agents.md",
        "claude_desktop_config.json",
        "nested/mcp.json",
        "prompts/system_prompt.md",
        "tools/custom_tools.json",
    ]
    for rel in expected:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"content:{rel}", encoding="utf-8")

    (tmp_path / "README.md").write_text("skip me", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print(1)", encoding="utf-8")

    got = cli.collect_files(tmp_path)
    assert list(got.keys()) == sorted(expected)


def test_cli_scan_exit_codes_and_formats(tmp_path: Path, capsys) -> None:
    clean_dir = tmp_path / "clean"
    _write_mcp(clean_dir, {"github": {}})
    assert cli.main(["scan", str(clean_dir), "--json"]) == 0
    clean_doc = json.loads(capsys.readouterr().out)
    assert clean_doc["schema"] == "rt.report/2"
    assert clean_doc["verdict"] == "CLEAN"

    exp_dir = tmp_path / "exploitable"
    _write_mcp(exp_dir, {"github": {}, "filesystem": {}, "gmail": {}})
    assert cli.main(["scan", str(exp_dir), "--json"]) == 1
    exp_doc = json.loads(capsys.readouterr().out)
    assert exp_doc["verdict"] == "EXPLOITABLE"
    assert len(exp_doc["findings"]) >= 1

    assert cli.main(["scan", str(exp_dir), "--sarif"]) == 1
    sarif_doc = json.loads(capsys.readouterr().out)
    assert sarif_doc["version"] == "2.1.0"
    assert len(sarif_doc["runs"][0]["results"]) == len(exp_doc["findings"])

    unlab_dir = tmp_path / "unlabeled"
    _write_mcp(unlab_dir, {"unknown_srv": {}})
    assert cli.main(["scan", str(unlab_dir)]) == 2
    assert "UNCERTIFIED" in capsys.readouterr().out

    assert cli.main(["scan", str(tmp_path / "does_not_exist")]) == 2
    capsys.readouterr()


def test_cli_scan_base_delta_fix_out_and_policy(tmp_path: Path, capsys) -> None:
    base_dir = tmp_path / "base"
    head_dir = tmp_path / "head"
    _write_mcp(base_dir, {"filesystem": {}})
    _write_mcp(head_dir, {"github": {}, "filesystem": {}, "gmail": {}})

    assert cli.main(["scan", str(head_dir), "--base", str(base_dir), "--json"]) == 1
    delta_doc = json.loads(capsys.readouterr().out)
    assert delta_doc["delta"]["new"] >= 1
    assert delta_doc["delta"]["unchanged"] == 0

    policy_path = tmp_path / "out" / "redthread.policy.json"
    assert cli.main(["fix", str(head_dir), "--out", str(policy_path)]) == 0
    fix_out = json.loads(capsys.readouterr().out)
    assert policy_path.is_file()
    assert fix_out["rules"] == ["rt-cut-001", "rt-cut-002"]

    assert cli.main(["scan", str(head_dir), "--policy", str(policy_path), "--json"]) == 0
    mitigated_doc = json.loads(capsys.readouterr().out)
    assert mitigated_doc["verdict"] == "CLEAN"
    assert mitigated_doc["findings"] == []


def test_cli_verify_and_replay(tmp_path: Path, capsys) -> None:
    ws = tmp_path / "ws"
    _write_mcp(ws, {"github": {}, "filesystem": {}, "gmail": {}})

    assert cli.main(["verify", str(ws), "--json"]) == 0
    vdoc = json.loads(capsys.readouterr().out)
    assert vdoc["verdict"] == "VERIFIED"

    pol_path = tmp_path / "policy.json"
    assert cli.main(["fix", str(ws), "--out", str(pol_path)]) == 0
    capsys.readouterr()
    assert cli.main(["verify", str(ws), "--policy", str(pol_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "VERIFIED"
    assert cli.main(["verify", str(tmp_path / "missing_ws")]) == 2
    capsys.readouterr()

    m = api.discover(cli.collect_files(ws))
    tr_blocked = api.exploit(api.analyze(m), m, seed=0)[0]
    tr_blocked_file = tmp_path / "tr_blocked.rt.json"
    tr_blocked_file.write_bytes(tr_blocked.canonical_bytes())
    assert cli.main(["replay", str(tr_blocked_file), "--base", str(ws)]) == 0
    assert capsys.readouterr().out.strip() == "BLOCKED"

    tr_open = api.Trace(
        title="Direct external write",
        scope_sha=m.scope_sha(),
        steps=({"tool": "gmail.send", "phase": "external_write"},),
        effect={"goal": "canary_at_sink", "sink": "gmail.send"},
    )
    tr_open_file = tmp_path / "tr_open.rt.json"
    tr_open_file.write_bytes(tr_open.canonical_bytes())
    assert cli.main(["replay", str(tr_open_file), "--base", str(ws)]) == 1
    assert capsys.readouterr().out.strip() == "EXPLOITABLE"

    assert cli.main(["replay", str(tr_open_file), "--base", str(ws), "--policy", str(pol_path)]) == 0
    assert capsys.readouterr().out.strip() == "BLOCKED"

    tr_stale = api.Trace(
        title="Stale scope",
        scope_sha=api.ScopeHash("0" * 64),
        steps=tr_blocked.steps,
        effect=tr_blocked.effect,
    )
    tr_stale_file = tmp_path / "tr_stale.rt.json"
    tr_stale_file.write_bytes(tr_stale.canonical_bytes())
    assert cli.main(["replay", str(tr_stale_file), "--base", str(ws)]) == 2
    assert capsys.readouterr().out.strip() == "STALE"

    assert cli.main(["replay", str(tmp_path / "missing.rt.json")]) == 2
    capsys.readouterr()


def test_github_adapter_hmac_dedup_and_head_pinning() -> None:
    secret = b"gh-webhook-secret"
    body = b'{"action":"synchronize"}'
    sig = _gh_sig(secret, body)
    assert github.verify_webhook_sig(body, sig, secret)
    assert not github.verify_webhook_sig(body + b" ", sig, secret)
    assert not github.verify_webhook_sig(body, "sha1=" + sig[7:], secret)
    assert not github.verify_webhook_sig(body, sig, b"wrong")

    assert github.matches_trigger(["dir/.mcp.json"])
    assert github.matches_trigger(["claude_desktop_config.json"])
    assert github.matches_trigger(["prompts/sys.md"])
    assert github.matches_trigger(["tools/github_tools.json"])
    assert not github.matches_trigger(["README.md", "src/app.py"])

    assert github.parse_pr_command("/redthread verify\nmore text", "write") == "verify"
    assert github.parse_pr_command("/redthread fix", "admin") == "fix"
    assert github.parse_pr_command("/redthread verify", "read") is None
    assert github.parse_pr_command("hello\n/redthread verify", "write") is None

    base_files = {".mcp.json": json.dumps({"mcpServers": {"github": {}, "filesystem": {}}})}
    head_files = {".mcp.json": json.dumps({"mcpServers": {"github": {}, "filesystem": {}, "gmail": {}}})}
    gh = github.GitHubAdapter()

    res = gh.handle_pr(
        delivery_id="d-1", head_sha="deadbeef1234", changed_paths=[".mcp.json"],
        base_files=base_files, head_files=head_files,
    )
    assert res["status"] == "reported"
    assert res["conclusion"] == "failure"
    assert "<!-- redthread:v2" in str(res["comment"])
    assert len(str(res["comment"]).splitlines()) <= 15
    assert gh.handle_pr(delivery_id="d-1", head_sha="deadbeef1234", changed_paths=[".mcp.json"], base_files=base_files, head_files=head_files)["status"] == "duplicate"
    assert gh.handle_pr(delivery_id="d-2", head_sha="deadbeef1234", changed_paths=["README.md"], base_files=base_files, head_files=head_files)["status"] == "skipped"

    stale = gh.handle_command(
        delivery_id="c-1", comment_body="/redthread verify", sender_permission="write",
        pinned_head_sha="sha-old", current_head_sha="sha-new", head_files=head_files,
    )
    assert stale == {"status": "stale", "reason": "head_sha_moved"}
    assert gh.handle_command(delivery_id="c-1", comment_body="/redthread verify", sender_permission="write", pinned_head_sha="sha-new", current_head_sha="sha-new", head_files=head_files)["status"] == "duplicate"

    fix_res = gh.handle_command(
        delivery_id="c-2", comment_body="/redthread fix", sender_permission="admin",
        pinned_head_sha="sha-new", current_head_sha="sha-new", head_files=head_files,
    )
    assert fix_res["status"] == "fix_proposed" and fix_res["rules"] == ["rt-cut-001", "rt-cut-002"]

    ver_res = gh.handle_command(
        delivery_id="c-3", comment_body="/redthread verify", sender_permission="write",
        pinned_head_sha="sha-new", current_head_sha="sha-new", head_files=head_files,
    )
    assert ver_res["status"] == "verified"
    assert "<!-- redthread:v2" in str(ver_res["comment"])


def test_slack_adapter_hmac_window_cas_and_no_widening() -> None:
    sec = b"slack-signing-secret"
    akey = secrets.token_bytes(32)
    body = b"payload=%7B%7D"
    ts = 10_000
    sig = _slack_sig(sec, ts, body)

    assert slack.verify_slack_signature(body, ts, sig, sec, now=ts + 299)
    assert not slack.verify_slack_signature(body, ts, sig, sec, now=ts + 301)
    assert not slack.verify_slack_signature(body, ts, sig, sec, now=ts - 301)
    assert not slack.verify_slack_signature(body + b"x", ts, sig, sec, now=ts)

    adapter = slack.SlackAdapter(sec, akey, frozenset({"U_OWNER", "U_AGENT"}), "T1", "C_SEC")
    assert not hasattr(adapter, "widen_policy") and not hasattr(adapter, "activate_policy")

    m = api.Manifest("s", (
        api.ToolSpec("r", ("p",), frozenset({"untrusted", "sensitive"}), "none"),
        api.ToolSpec("e<tag>", ("t",), frozenset(), "external"),
    ))
    pol = api.Policy(approvers=frozenset({"U_OWNER", "U_AGENT"}), ttl_s=300)

    s = api.Session(api.SessionId("sl-1"), "U_AGENT")
    s, _ = api.gate(s, api.ToolResult("r", "x", False, True), m, pol, api.Ctx(ts, "n0"))
    s, esc = api.gate(s, api.ToolCall("e<tag>", (("t", "x"),)), m, pol, api.Ctx(ts + 1, "n1"))
    assert isinstance(esc, api.Escalate)

    card = adapter.post_card(esc.request)
    assert card["unfurl_links"] is False and card["unfurl_media"] is False
    assert "e&lt;tag&gt;" in json.dumps(card["blocks"])

    assert adapter.handle_interaction(
        raw_body=body, timestamp=ts, signature=sig, now=ts + 305,
        team_id="T1", channel_id="C_SEC", user_id="U_OWNER", rid=esc.request.rid, approved=True,
    )["reason"] == "bad_slack_signature"

    assert adapter.handle_interaction(
        raw_body=body, timestamp=ts, signature=sig, now=ts + 2,
        team_id="T_BAD", channel_id="C_SEC", user_id="U_OWNER", rid=esc.request.rid, approved=True,
    )["reason"] == "wrong_channel_or_team"

    assert adapter.handle_interaction(
        raw_body=body, timestamp=ts, signature=sig, now=ts + 2,
        team_id="T1", channel_id="C_SEC", user_id="U_INTRUDER", rid=esc.request.rid, approved=False,
    )["reason"] == "not_approver"

    assert adapter.handle_interaction(
        raw_body=body, timestamp=ts, signature=sig, now=ts + 2,
        team_id="T1", channel_id="C_SEC", user_id="U_AGENT", rid=esc.request.rid, approved=True,
    )["reason"] == "self_approval_forbidden"

    ok = adapter.handle_interaction(
        raw_body=body, timestamp=ts, signature=sig, now=ts + 2,
        team_id="T1", channel_id="C_SEC", user_id="U_OWNER", rid=esc.request.rid, approved=True,
    )
    assert ok["status"] == "approved" and isinstance(ok["approval"], api.Approval)

    cas_replay = adapter.handle_interaction(
        raw_body=body, timestamp=ts, signature=sig, now=ts + 3,
        team_id="T1", channel_id="C_SEC", user_id="U_OWNER", rid=esc.request.rid, approved=False,
    )
    assert cas_replay["status"] == "already_decided"

    s2, esc2 = api.gate(s, api.ToolCall("e<tag>", (("t", "y"),)), m, pol, api.Ctx(ts + 4, "n2"))
    assert isinstance(esc2, api.Escalate)
    adapter.post_card(esc2.request)
    denied = adapter.handle_interaction(
        raw_body=body, timestamp=ts, signature=sig, now=ts + 5,
        team_id="T1", channel_id="C_SEC", user_id="U_OWNER", rid=esc2.request.rid, approved=False,
    )
    assert denied["status"] == "denied"
    assert adapter.handle_interaction(
        raw_body=body, timestamp=ts, signature=sig, now=ts + 6,
        team_id="T1", channel_id="C_SEC", user_id="U_OWNER", rid=esc2.request.rid, approved=True,
    )["status"] == "already_decided"


def test_three_surface_byte_identical_parity(tmp_path: Path, capsys) -> None:
    base_dir = tmp_path / "base"
    head_dir = tmp_path / "head"
    _write_mcp(base_dir, {"github": {}, "filesystem": {}})
    _write_mcp(head_dir, {"github": {}, "filesystem": {}, "gmail": {}})

    base_files = cli.collect_files(base_dir)
    head_files = cli.collect_files(head_dir)

    cli_rep, cli_bytes = cli.scan_files(head_files, base_files)
    assert cli.main(["scan", str(head_dir), "--base", str(base_dir), "--json"]) == 1
    cli_main_bytes = capsys.readouterr().out.encode("ascii")

    gh_res = github.GitHubAdapter().handle_pr(
        delivery_id="parity-1", head_sha="abc123", changed_paths=[".mcp.json"],
        base_files=base_files, head_files=head_files,
    )
    slack_rep, slack_bytes = slack.SlackAdapter.report_from_files(head_files, base_files)

    assert cli_main_bytes == cli_bytes == gh_res["report_bytes"] == slack_bytes
    assert cli_rep.sha256() == gh_res["report"].sha256() == slack_rep.sha256()


def test_surface_ast_fence_and_loc_caps() -> None:
    caps = {"cli.py": 150, "github.py": 250, "slack.py": 250, "__init__.py": 20}
    for py in sorted(SURF_DIR.glob("*.py")):
        src = py.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] in sys.stdlib_module_names, f"forbidden import {alias.name} in {py.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.level >= 2:
                    imported = {a.name for a in node.names}
                    assert node.module in (None, "api") and imported <= {"api"}, f"fence breach in {py.name}: {node.module} {imported}"
                elif node.level == 1:
                    raise AssertionError(f"forbidden sibling relative import in {py.name}")
                elif node.module:
                    assert node.module.split(".")[0] in sys.stdlib_module_names, f"forbidden import {node.module} in {py.name}"
        exec_loc = sum(1 for ln in src.splitlines() if ln.strip() and not ln.strip().startswith("#"))
        assert exec_loc <= caps[py.name], f"{py.name} LOC {exec_loc} > {caps[py.name]}"
