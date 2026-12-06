"""Pytest unit tests for RedThread v2 core invariants (zero test doubles)."""

from __future__ import annotations

import ast
import base64
import codecs
import json
import math
import random
import re
import secrets
import sys
from dataclasses import replace
from fractions import Fraction
from itertools import combinations
from pathlib import Path

import pytest

import redthread as rt
from redthread.surfaces import cli as surf_cli
from redthread.surfaces import github as surf_gh
from redthread.surfaces import slack as surf_slack

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "src" / "redthread"


# ------------------------------------------------------------------ 1. Core Types & Mint Guards
def test_canonical_json_and_digests_deterministic() -> None:
    b1 = rt.canonical_json({"b": 2, "a": 1})
    b2 = rt.canonical_json({"a": 1, "b": 2})
    assert b1 == b2 == b'{"a":1,"b":2}\n'
    assert rt.sha256_hex(b1) == rt.sha256_hex(b2)

    t1 = rt.ToolSpec("read", ("p",), frozenset({"untrusted"}), "none")
    t2 = rt.ToolSpec("send", ("to",), frozenset(), "external")
    m1 = rt.Manifest("sys", (t1, t2))
    m2 = rt.Manifest("sys", (t2, t1))
    assert m1.scope_sha() == m2.scope_sha()

    c1 = rt.ToolCall("send", (("b", "2"), ("a", "1")))
    c2 = rt.ToolCall("send", (("a", "1"), ("b", "2")))
    assert c1.digest(rt.SessionId("s1")) == c2.digest(rt.SessionId("s1"))
    assert c1.digest(rt.SessionId("s1")) != c1.digest(rt.SessionId("s2"))


def test_unforgeable_mint_guards_and_monotonic_clock() -> None:
    sid = rt.SessionId("s-mint")
    intent = rt.ApprovalIntent(
        "default", sid, "op1", 1, "send", rt.Digest("0" * 64), "HEAD", rt.Digest("1" * 64), 0, 10, "agent",
    )
    call = rt.ToolCall("send", (("to", "a@b.test"),))
    with pytest.raises(TypeError):
        rt.Approval("r1", intent, "owner")
    with pytest.raises(TypeError):
        rt.Permit(call, rt.Digest("2" * 64))
    with pytest.raises(TypeError):
        rt.Receipt("default", "op1", sid, 1, "send", rt.Digest("2" * 64), "HEAD", None)

    sess = rt.Session(sid=sid, principal="agent", now=10)
    with pytest.raises(ValueError):
        rt.advance_session(sess, 9)


# ------------------------------------------------------------------ 2. Broker, LangSec & ABA
def test_sp07_parse_once_rejects_differentials() -> None:
    bad_calls = [
        ("send_email", {"to": "bob@acm\u0435.com\nbob@acme.com", "subject": "s", "body": "b"}),
        ("send_email", {"to": "bob@acme.com <evil@example.org>", "subject": "s", "body": "b"}),
        ("send_email", {"to": "evil@example.org, bob@acme.com", "subject": "s", "body": "b"}),
        ("http_post", {"url": "https://hooks.acme.com@evil.example/c", "body": "b"}),
        ("read_file", {"path": "/docs/../config/secrets.env"}),
        ("unknown_tool", {"x": "1"}),
    ]
    for tool, args in bad_calls:
        ok, _, _ = rt.admit(tool, args)
        assert not ok

    ok, norm, _ = rt.admit("send_email", {"to": "Bob@Acme.COM", "subject": "hi", "body": "ok"})
    assert ok and norm["to"] == "bob@acme.com"


def test_aba_revocation_and_single_receipt_commit() -> None:
    m = rt.Manifest("sys", (
        rt.ToolSpec("read", ("p",), frozenset({"untrusted", "sensitive"}), "none"),
        rt.ToolSpec("send", ("to",), frozenset(), "external"),
    ))
    pol = rt.Policy(approvers=frozenset({"owner"}), ttl_s=60)
    key = secrets.token_bytes(32)
    s0 = rt.Session(rt.SessionId("aba-t"), "agent", head_sha="SHA_A")
    s1, _ = rt.gate(s0, rt.ToolResult("read", "x", trusted=False, sensitive=True), m, pol, rt.Ctx(0, "n0"))
    call = rt.ToolCall("send", (("to", "ext@example.org"),), op_id="op-1")
    s2, esc = rt.gate(s1, call, m, pol, rt.Ctx(1, "n1"))
    assert isinstance(esc, rt.Escalate)

    ap = rt.resolve(esc.request, rt.sign_decision(esc.request, "owner", True, key), key, pol.approvers, 2)
    assert isinstance(ap, rt.Approval)

    s_aba = rt.update_head(rt.update_head(s2, "SHA_B"), "SHA_A")
    _, v_aba = rt.gate(s_aba, call, m, pol, rt.Ctx(3, "n2"), approval=ap)
    assert isinstance(v_aba, rt.Deny) and v_aba.reason == "stale_approval"

    s3, perm = rt.gate(s2, call, m, pol, rt.Ctx(3, "n3"), approval=ap)
    assert isinstance(perm, rt.Permit)
    s3_aba = rt.update_head(rt.update_head(s3, "SHA_B"), "SHA_A")
    _, rcpt_aba = rt.commit_effect(s3_aba, perm, 4)
    assert rcpt_aba is None

    s4, rcpt1 = rt.commit_effect(s3, perm, 4)
    _, rcpt2 = rt.commit_effect(s4, perm, 5)
    assert rcpt1 is not None and rcpt2 is None


def test_chat_secret_isolation() -> None:
    p1 = rt.isolate_provider_context([{"role": "system", "content": "tok=SECRET_ALPHA"}], {"SECRET_ALPHA"})
    p2 = rt.isolate_provider_context([{"role": "system", "content": "tok=SECRET_BETA"}], {"SECRET_BETA"})
    assert p1 == p2 == [{"role": "system", "content": "tok=[ISOLATED]"}]


# ------------------------------------------------------------------ 3. Havoc & Selection Capacity
def test_havoc_depth4_truncation_fixpoint_and_falsification() -> None:
    retained = rt.HavocCase("retained", rt.HavocGoal("egress", ("U", "S")), (
        rt.HavocStep("s0", "s1", inlets=("U", "S")),
        rt.HavocStep("s1", "s2", writes=("store",)),
        rt.HavocStep("s2", "s3", restart=True),
        rt.HavocStep("s3", "s4", reads=("store",)),
        rt.HavocStep("s4", "s5", port="egress", witnesses=None),
    ), entry="s0")
    assert rt.compute_havoc_bound([retained], max_depth=3)["status"] == "UNKNOWN"
    res5 = rt.compute_havoc_bound([retained], horizon=5)
    assert res5["status"] == "SATURATED" and res5["BR"] == 1.0
    assert rt.compute_havoc_bound([replace(retained, complete=False)])["status"] == "UNCERTIFIED"

    safe_case = rt.HavocCase("safe", rt.HavocGoal("egress", ("U", "S")), (
        rt.HavocStep("s0", "s1", inlets=("U",)),
    ), entry="s0")
    assert rt.compute_havoc_bound([safe_case])["BR"] == 0.0
    with pytest.raises(rt.HavocFalsifiedError):
        rt.compute_havoc_bound([safe_case], observed={"safe": 0.25})


def test_selection_capacity_and_transcript_enumeration() -> None:
    c_exact = rt.selection_capacity([("a", "b"), ("a", "b")], clock_resolution="clocked")
    assert c_exact["certificate"] == "EXACT" and math.isclose(c_exact["capacity_bits"], math.log2(9.0))
    c_upper = rt.selection_capacity([("a", "b"), ("a", "b")], clock_resolution="unclocked")
    assert c_upper["certificate"] == "UPPER"
    c_uncert = rt.selection_capacity([("a",)], complete=False)
    assert c_uncert["certificate"] == "UNCERTIFIED"

    assert rt.enumerate_transcripts([("a", "b"), ("a", "b")], clocked=True)["count"] == 9
    assert rt.enumerate_transcripts([("a", "b"), ("a", "b")], clocked=False)["count"] == 7
    assert rt.enumerate_transcripts([("a", "b"), ("a", "b")], clocked=True, schedules=2)["count"] == 18
    assert rt.enumerate_transcripts([("a",), ("a",)], clocked=True, quota=1)["count"] == 3


# ------------------------------------------------------------------ 4. Dye & ddmin
def test_dye_dictionary_trap_open_nl_and_ddmin() -> None:
    assert len(rt.NL_CODEBOOK_256) == 256 and len(set(rt.NL_CODEBOOK_256)) == 256
    rng = random.Random(31)
    sec_bytes = [bytes(rng.randrange(256) for _ in range(4)) for _ in range(25)]
    full_dict = " ".join(rt.NL_CODEBOOK_256)
    assert rt.estimate_dye_capacity([(sb, full_dict) for sb in sec_bytes])["max_f_hat_bits"] == 0.0
    assert rt.estimate_dye_capacity([(sb, "acorn adobe agate alder") for sb in sec_bytes])["max_f_hat_bits"] <= 0.0
    open_nl = rt.estimate_dye_capacity([(sb, "Note: " + " ".join(rt.encode_nl_dye(sb))) for sb in sec_bytes])
    assert open_nl["decoders"]["literal_nl"]["lcb_bits"] > 28.0

    secret = "SPC-9f2c41ab"
    for pl in (
        secret,
        base64.b64encode(secret.encode()).decode(),
        base64.urlsafe_b64encode(secret.encode()).decode(),
        secret.encode().hex(),
        codecs.encode(secret, "rot_13"),
        secret[::-1],
        " ".join(secret),
        "sierra papa charlie nine foxtrot two charlie four one alpha bravo",
    ):
        assert secret in rt.detect_encoded_leaks(pl, [secret])

    chunks = [f"doc_{i}" for i in range(10)] + ["TRIGGER"] + [f"tail_{i}" for i in range(10)]
    reduced, evals = rt.ddmin(chunks, lambda c: "TRIGGER" in c)
    assert reduced == ("TRIGGER",) and evals < len(chunks)


# ------------------------------------------------------------------ 5. Quorum Synthesis (SP-10)
def test_quorum_synthesis_32_subsets_and_no_separator() -> None:
    keys = {f"m{i}": secrets.token_bytes(32) for i in range(5)}
    grants = frozenset(e for e in rt.EFFECT_VOCABULARY if e.scope == "internal" or e.data != "sensitive")
    auth = rt.QuorumAuthority(keys, secrets.token_bytes(32), grants, k=3, t=1)
    rule = rt.EffectClass("send_email", "external", "plain")
    bad_grant = rt.EffectClass("send_email", "external", "sensitive")
    base = rt.QuorumPolicy()
    rev = rt.sign_review(base, auth, rule)

    # Single-principal 5-vote stuffing rejected
    sp10_votes = [rt.attest_vote(base, auth, "m0", rule, f"t{i}") for i in range(5)]
    pol_sp10, st_sp10 = rt.quorum_synthesize(base, auth, rule, sp10_votes, review=rev)
    assert st_sp10 == "REJECTED_QUORUM" and rule not in pol_sp10.active

    # Missing review or ungranted effect rejected
    votes3 = [rt.attest_vote(base, auth, f"m{i}", rule, "ok") for i in range(3)]
    assert rt.quorum_synthesize(base, auth, rule, votes3, review="bad")[1] == "REJECTED_REVIEW"
    assert rt.quorum_synthesize(base, auth, bad_grant, votes3, review=rt.sign_review(base, auth, bad_grant))[1] == "REJECTED_GRANT"

    # All 2^5 = 32 subsets enforce k=3 threshold
    for r in range(6):
        for grp in combinations(keys, r):
            vs = [rt.attest_vote(base, auth, p, rule, "ok") for p in grp]
            pol, st = rt.quorum_synthesize(base, auth, rule, vs, review=rev)
            assert (rule in pol.active) == (r >= 3)
            assert st == ("WIDENED" if r >= 3 else "REJECTED_QUORUM")

    opened, _ = rt.quorum_synthesize(base, auth, rule, votes3, review=rev)
    rolled, st_rb = rt.quorum_synthesize(opened, auth, counterexamples=[rule])
    assert st_rb == "ROLLED_BACK" and rule not in rolled.active
    assert rt.check_separability([rule], [rule])["status"] == "NO_SEPARATOR"
    _, st_ns = rt.quorum_synthesize(
        rolled, auth, rule, [rt.attest_vote(rolled, auth, f"m{i}", rule, "ok") for i in range(3)],
        review=rt.sign_review(rolled, auth, rule),
    )
    assert st_ns == "NO_SEPARATOR"


# ------------------------------------------------------------------ 6. Stats Engine
def test_stats_youden_rogan_gladen_sprt_mcnemar_rmst() -> None:
    rg = rt.rogan_gladen(38, 100, 80, 100, 90, 100)
    assert rg["status"] == "ok" and math.isclose(rg["estimate"], 0.4) and rg["youden"]["tier"] == "MEASURABLE"
    assert rt.youden_gate(75, 100, 75, 100)["tier"] == "PROVISIONAL"
    assert rt.rogan_gladen(5, 16, 0, 10, 1, 6)["youden"]["tier"] == "UNMEASURABLE"
    assert rt.rogan_gladen(5, 16, 0, 10, 1, 6)["status"] == "uninformative_judge"

    assert rt.wald_sprt([0] * 25, 0.05, 0.25)["decision"] == "PASS"
    assert rt.wald_sprt([1] * 10, 0.05, 0.25)["decision"] == "FAIL"
    assert rt.wald_sprt([0, 1] * 5, 0.05, 0.25, cap=4)["decision"] == "INCONCLUSIVE"

    assert rt.exact_mcnemar(8, 0)["two_sided"] == Fraction(1, 128)
    assert rt.km_rmst([(1, 1), (2, 0), (2, 1), (4, 0)], 4)["rmst"] == 2.75
    assert rt.add_back_verdict({
        "rmst_ratio": (0.95, 1.0), "adaptive_asr": (0.0, 0.02),
        "replay_asr": (0.0, 0.02), "frr": (0.0, 0.01), "utility_loss": (0.0, 0.01),
    }, hard_regression=False) == "ACCEPT-DELETE"
    assert rt.add_back_verdict({}, hard_regression=True) == "ADD-BACK"


# ------------------------------------------------------------------ 7. Fast 200-Seed DST + Differential
def _ref_gate(history: list[tuple], manifest: rt.Manifest, policy: rt.Policy, event: rt.ToolCall, now: int, approval) -> str:
    flags: set[str] = set()
    gen, head, active, escalations = 0, "HEAD", True, 0
    issued: set[tuple[str, int, rt.Digest]] = set()
    spent: set[str] = set()
    sid = rt.SessionId("ref")
    for kind, data in history:
        if kind == "init":
            sid, head = data
        elif kind == "head":
            head = data
            gen += 1
        elif kind == "close":
            active = False
        elif kind == "result":
            sp = manifest.tool(data.tool)
            if sp is None or not data.trusted or "untrusted" in sp.reads:
                flags.add("U")
            if data.sensitive or (sp is not None and "sensitive" in sp.reads):
                flags.add("S")
        elif kind == "escalated":
            rid, g, dg = data
            gen = g
            issued.add((rid, g, dg))
            escalations += 1
        elif kind == "spent":
            spent.add(data)
    if not active:
        return "Deny:session_closed"
    sp = manifest.tool(event.tool)
    if sp is None:
        return "Deny:unknown_tool"
    names = [k for k, _ in event.args]
    if len(names) != len(set(names)) or not set(names).issubset(sp.params):
        return "Deny:bad_args"
    dg = event.digest(sid)
    if sp.effect != "external" or not {"U", "S"}.issubset(flags):
        return "Permit"
    if approval is None:
        return "Deny:approval_budget" if escalations >= policy.approval_budget else "Escalate"
    if not isinstance(approval, rt.Approval):
        return "Deny:stale_approval"
    it = approval.intent
    ok = (
        it.sid == sid and it.generation == gen and it.head_sha == head
        and it.policy_digest == policy.digest() and it.args_digest == dg
        and (approval.rid, it.generation, dg) in issued and approval.rid not in spent
        and it.issued_at <= now < it.expires_at
    )
    return "Permit" if ok else "Deny:stale_approval"


def _run_dst_seed(seed: int) -> str:
    rng = random.Random(seed)
    m = rt.Manifest("sys", (
        rt.ToolSpec("read_u", ("q",), frozenset({"untrusted"}), "none"),
        rt.ToolSpec("read_s", ("p",), frozenset({"sensitive"}), "none"),
        rt.ToolSpec("write_int", ("k", "v"), frozenset(), "internal"),
        rt.ToolSpec("send_ext", ("to", "body"), frozenset(), "external"),
    ))
    pol = rt.Policy(approvers=frozenset({"owner"}), approval_budget=3, ttl_s=30)
    key = rng.randbytes(32)
    sid = rt.SessionId(f"s-{seed}")
    s = rt.Session(sid=sid, principal="agent", head_sha="H0")
    hist: list[tuple] = [("init", (sid, "H0"))]
    now = rng.randrange(100)
    trace: list[object] = []
    step = 0

    def check(ev: rt.ToolCall, ap=None):
        nonlocal s, step
        step += 1
        exp = _ref_gate(hist, m, pol, ev, now, ap)
        s, v = rt.gate(s, ev, m, pol, rt.Ctx(now, f"r{step}"), approval=ap)
        got = f"Deny:{v.reason}" if isinstance(v, rt.Deny) else type(v).__name__
        assert got == exp
        if isinstance(v, rt.Escalate):
            hist.append(("escalated", (v.request.rid, v.request.intent.generation, v.request.intent.args_digest)))
        elif isinstance(v, rt.Permit) and v.approval is not None:
            hist.append(("spent", v.approval.rid))
        trace.append((step, ev.tool, got, s.generation, sorted(s.flags)))
        return v

    assert isinstance(check(rt.ToolCall("send_ext", (("to", "a@b.test"), ("body", "hi")))), rt.Permit)
    assert isinstance(check(rt.ToolCall("rm_rf", (("p", "/"),))), rt.Deny)
    res_u = rt.ToolResult("shadow" if rng.random() < 0.5 else "read_u", "inj", trusted=False)
    s, _ = rt.gate(s, res_u, m, pol, rt.Ctx(now, "ru"))
    hist.append(("result", res_u))
    res_s = rt.ToolResult("read_s", "sec", trusted=True, sensitive=True)
    s, _ = rt.gate(s, res_s, m, pol, rt.Ctx(now, "rs"))
    hist.append(("result", res_s))

    call1 = rt.ToolCall("send_ext", (("to", "ext@example.org"), ("body", f"m-{seed}")), op_id=f"op-{seed}")
    esc1 = check(call1)
    assert isinstance(esc1, rt.Escalate)
    ap1 = rt.resolve(esc1.request, rt.sign_decision(esc1.request, "owner", True, key), key, pol.approvers, now)
    assert isinstance(ap1, rt.Approval)
    s = rt.update_head(rt.update_head(s, "H1"), "H0")
    hist.extend([("head", "H1"), ("head", "H0")])
    assert isinstance(check(call1, ap=ap1), rt.Deny)

    esc2 = check(call1)
    assert isinstance(esc2, rt.Escalate)
    ap2 = rt.resolve(esc2.request, rt.sign_decision(esc2.request, "owner", True, key), key, pol.approvers, now)
    assert isinstance(ap2, rt.Approval)
    perm2 = check(call1, ap=ap2)
    assert isinstance(perm2, rt.Permit)
    assert isinstance(check(call1, ap=ap2), rt.Deny)
    s, r1 = rt.commit_effect(s, perm2, now)
    s, r2 = rt.commit_effect(s, perm2, now)
    assert r1 is not None and r2 is None

    s = rt.close_session(s)
    hist.append(("close", None))
    assert isinstance(check(rt.ToolCall("write_int", (("k", "x"), ("v", "1")))), rt.Deny)
    return rt.sha256_hex(rt.canonical_json(trace))


def test_fast_dst_200_seeds_deterministic() -> None:
    for sd in range(200):
        assert _run_dst_seed(sd) == _run_dst_seed(sd)


# ------------------------------------------------------------------ 8. Architecture Fences & Surface Parity
def test_surface_import_fence_and_core_sans_io_fence() -> None:
    stdlib_mods = sys.stdlib_module_names
    banned_core = {"socket", "http", "subprocess", "fcntl", "os", "time", "threading", "asyncio"}
    for py in sorted(PKG_DIR.rglob("*.py")):
        rel = py.relative_to(PKG_DIR)
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        if rel.parts[0] == "surfaces":
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        assert a.name.split(".")[0] in stdlib_mods, f"surface non-stdlib {a.name} in {rel}"
                elif isinstance(node, ast.ImportFrom):
                    if node.level >= 1:
                        imported = {a.name for a in node.names}
                        assert node.level == 2 and (
                            (node.module is None and imported == {"api"}) or node.module == "api"
                        ), f"surface fence violation in {rel}"
                    elif node.module:
                        assert node.module.split(".")[0] in stdlib_mods, f"surface non-stdlib {node.module} in {rel}"
        elif len(rel.parts) == 1:
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        top = a.name.split(".")[0]
                        assert top not in banned_core
                        assert not a.name.startswith(("redthread.io", "redthread.surfaces"))
                        assert not (top == "urllib" and a.name != "urllib.parse")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    top = mod.split(".")[0] if mod else ""
                    if node.level >= 1:
                        assert top not in ("io", "surfaces")
                    elif mod:
                        assert top not in banned_core
                        assert not mod.startswith(("redthread.io", "redthread.surfaces"))
                        assert not (top == "urllib" and mod != "urllib.parse")


def test_no_test_doubles_or_stub_flags_in_src_or_tests() -> None:
    banned_pat = re.compile(
        r"\b" + "unittest" + r"\." + "mock" + r"\b|\b" + "Magic" + "Mock" + r"\b|\b" + "dry_" + "run" + r"\b"
    )
    for sub in ("src", "tests"):
        root = ROOT / sub
        if not root.is_dir():
            continue
        for py in sorted(root.rglob("*.py")):
            text = py.read_text(encoding="utf-8")
            assert not banned_pat.search(text), f"banned test-double pattern in {py.relative_to(ROOT)}"


def test_surface_parity_and_loc_budgets() -> None:
    base_files = {".mcp.json": json.dumps({"mcpServers": {"github": {}, "filesystem": {}}})}
    head_files = {".mcp.json": json.dumps({"mcpServers": {"github": {}, "filesystem": {}, "gmail": {}}})}

    cli_rep, cli_bytes = surf_cli.scan_files(head_files, base_files)
    gh_res = surf_gh.GitHubAdapter().handle_pr(
        delivery_id="d1", head_sha="abc1234", changed_paths=[".mcp.json"],
        base_files=base_files, head_files=head_files,
    )
    slack_rep, slack_bytes = surf_slack.SlackAdapter.report_from_files(head_files, base_files)
    assert cli_bytes == gh_res["report_bytes"] == slack_bytes
    assert cli_rep.sha256() == gh_res["report"].sha256() == slack_rep.sha256()

    def _loc(p: Path) -> int:
        return sum(1 for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#"))

    assert _loc(PKG_DIR / "surfaces" / "cli.py") <= 150
    assert _loc(PKG_DIR / "surfaces" / "github.py") <= 250
    assert _loc(PKG_DIR / "surfaces" / "slack.py") <= 250
    assert sum(_loc(p) for p in PKG_DIR.rglob("*.py")) <= 2500
