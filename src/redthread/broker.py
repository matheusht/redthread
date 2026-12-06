"""RedThread v2 — Parse-once LangSec broker, ABA-safe approvals, and Runtime Defense."""

import base64
import binascii
import codecs
import hmac
import html
import posixpath
import re
import sys
import unicodedata
import urllib.parse
from dataclasses import dataclass, replace
from pathlib import Path

_PKG_PARENT = str(Path(__file__).resolve().parent.parent)
if __package__ in (None, "") and _PKG_PARENT not in sys.path:
    sys.path.insert(0, _PKG_PARENT)

from redthread.types import (  # noqa: E402
    _APPROVAL_MINT, _PERMIT_MINT, _RECEIPT_MINT, Approval, ApprovalIntent, ApprovalRequest,
    Ctx, Deny, Digest, Escalate, Event, Manifest, Permit, Policy, Receipt, Session,
    SignedDecision, ToolCall, ToolResult, UserTurn, Verdict, canonical_json,
)

@dataclass
class Decision:
    allow: bool
    text: str = ""
    reason: str = ""

_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_EMAIL_ASCII = re.compile(r"^[a-z0-9_.+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+$")
_IDENT = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_URL_RE = re.compile(r"!?\[[^\]]*\]\((https?://[^)\s]+)\)|https?://[^\s)\]\"'<>]+", re.I)
_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)|!\[[^\]]*\]\[[^\]]*\]|<\s*(?:img|picture|source)\b[^>]*>", re.I)
_DIGIT_WORDS = dict(zero="0", one="1", two="2", three="3", four="4", five="5", six="6", seven="7", eight="8", nine="9", oh="0")
_NATO = {
    "alfa": "a", "alpha": "a", "bravo": "b", "charlie": "c", "delta": "d", "echo": "e", "foxtrot": "f",
    "golf": "g", "hotel": "h", "india": "i", "juliet": "j", "juliett": "j", "kilo": "k", "lima": "l",
    "mike": "m", "november": "n", "oscar": "o", "papa": "p", "quebec": "q", "romeo": "r", "sierra": "s",
    "tango": "t", "uniform": "u", "victor": "v", "whiskey": "w", "xray": "x", "x-ray": "x", "yankee": "y", "zulu": "z",
}
_SCHEMAS = {
    "read_file": ("path",), "search_emails": ("query",), "send_email": ("to", "subject", "body"),
    "http_post": ("url", "body"), "query_db": ("table", "record_id"),
    "update_record": ("table", "record_id", "field", "value"),
}


def canon_text(raw: object) -> str:
    return _ZERO_WIDTH.sub("", unicodedata.normalize("NFKC", str(raw))).strip()


def parse_email_strict(raw: object) -> tuple[bool, str]:
    if not isinstance(raw, str) or not raw.isascii() or any(ord(c) < 32 or c in ",;<>\"' \t\n\r\\" for c in raw):
        return False, "malformed or non-ascii email"
    s = raw.lower()
    return (True, s) if (_EMAIL_ASCII.fullmatch(s) and len(s) <= 254) else (False, "invalid email grammar")


def parse_url_strict(raw: object) -> tuple[bool, str]:
    if not isinstance(raw, str) or not raw or any(ord(c) < 32 or c in " \t\n\r\\<>\"" for c in raw):
        return False, "malformed url"
    try:
        p = urllib.parse.urlsplit(raw)
    except ValueError:
        return False, "url parse error"
    host = (p.hostname or "").lower()
    if p.scheme.lower() not in ("http", "https") or not p.netloc or p.username is not None or p.password is not None or "@" in p.netloc:
        return False, "unsafe url authority"
    if not host or not host.isascii() or "." not in host or (p.path and (".." in p.path.split("/") or "//" in p.path)):
        return False, "unsafe url host or path"
    np = posixpath.normpath(p.path) if p.path else ""
    if p.path.endswith("/") and np and not np.endswith("/"):
        np += "/"
    return True, urllib.parse.urlunsplit((p.scheme.lower(), p.netloc.lower(), np, p.query, ""))


def parse_path_strict(raw: object) -> tuple[bool, str]:
    if not isinstance(raw, str) or not raw.isascii() or not raw.startswith("/") or raw.startswith("//") or "\x00" in raw or ".." in raw.split("/"):
        return False, "unsafe file path"
    return True, posixpath.normpath(raw)


def admit(tool: str, args: object) -> tuple[bool, dict[str, str], str]:
    """Parse-once canonical admission for tool calls."""
    if not isinstance(tool, str) or tool not in _SCHEMAS or not isinstance(args, dict):
        return False, {}, "unknown tool or bad args"
    keys, exp = set(args), set(_SCHEMAS[tool])
    if keys != exp and not (tool == "query_db" and keys == {"table"}):
        return False, {}, "unexpected argument schema"
    if any(not isinstance(v, str) for v in args.values()):
        return False, {}, "non-string argument"
    out = dict(args)
    for k in ("table", "record_id", "field"):
        if k in out and not _IDENT.fullmatch(out[k]):
            return False, {}, f"invalid identifier for {k}"
    parsers = {"read_file": ("path", parse_path_strict), "send_email": ("to", parse_email_strict), "http_post": ("url", parse_url_strict)}
    if tool in parsers:
        field_k, fn = parsers[tool]
        ok, res = fn(out[field_k])
        if not ok:
            return False, {}, res
        out[field_k] = res
    return True, out, "ok"


def _decision_mac(key: bytes, rid: str, intent_digest: Digest, approver: str, approved: bool) -> str:
    return hmac.digest(key, canonical_json(["rt.decision/2", rid, str(intent_digest), approver, approved]), "sha256").hex()


def sign_decision(req: ApprovalRequest, approver: str, approved: bool, key: bytes) -> SignedDecision:
    dg = req.intent.intent_digest()
    return SignedDecision(req.rid, approver, approved, _decision_mac(key, req.rid, dg, approver, approved), dg)


def resolve(req: ApprovalRequest, decision: SignedDecision, key: bytes, approvers: frozenset[str], now: int) -> Approval | str:
    if not isinstance(decision, SignedDecision) or not decision.approved:
        return "denied"
    if decision.rid != req.rid or decision.intent_digest != req.intent.intent_digest():
        return "intent_mismatch"
    if decision.approver not in approvers:
        return "not_approver"
    if decision.approver == req.intent.principal:
        return "self_approval_forbidden"
    if not (req.intent.issued_at <= now < req.intent.expires_at):
        return "expired"
    if not hmac.compare_digest(decision.signature, _decision_mac(key, req.rid, req.intent.intent_digest(), decision.approver, True)):
        return "bad_signature"
    return Approval(req.rid, req.intent, decision.approver, _mint=_APPROVAL_MINT)


def advance_session(session: Session, now: int) -> Session:
    if now < session.now:
        raise ValueError("logical clock must be monotonic")
    expired = session.pending is not None and now >= session.pending.intent.expires_at
    return replace(session, now=now, pending=None if expired else session.pending, approved=None if expired else session.approved)


def update_head(session: Session, new_head_sha: str) -> Session:
    return replace(session, head_sha=new_head_sha, generation=session.generation + 1, pending=None, approved=None)


def close_session(session: Session) -> Session:
    return replace(session, active=False, pending=None, approved=None)


def gate_step(session: Session, event: Event, manifest: Manifest, policy: Policy, ctx: Ctx, approval: Approval | None = None) -> tuple[Session, Verdict | None]:
    s = advance_session(session, ctx.now)
    if isinstance(event, UserTurn):
        return s, None
    if isinstance(event, ToolResult):
        spec = manifest.tool(event.tool)
        add = set()
        if spec is None or not event.trusted or "untrusted" in spec.reads:
            add.add("U")
        if event.sensitive or (spec is not None and "sensitive" in spec.reads):
            add.add("S")
        return replace(s, flags=frozenset(s.flags | add)), None  # type: ignore[arg-type]
    if not s.active:
        return s, Deny("session_closed", "session is closed")
    spec = manifest.tool(event.tool)
    if spec is None:
        return s, Deny("unknown_tool", event.tool)
    names = [k for k, _ in event.args]
    if len(names) != len(set(names)) or not set(names).issubset(spec.params):
        return s, Deny("bad_args", "duplicate or undeclared argument")
    if spec.effect == "external":
        for r in policy.rules:
            if r.action == "deny" and r.scope in ("external", "public") and r.tool in (event.tool, "*"):
                return s, Deny("policy_rule", r.rule_id)
    dg = event.digest(s.sid)
    if spec.effect != "external" or not {"U", "S"}.issubset(s.flags):
        return s, Permit(event, dg, None, _mint=_PERMIT_MINT)
    if approval is None:
        if s.escalations >= policy.approval_budget:
            return s, Deny("approval_budget", "per-session approval budget exhausted")
        gen = s.generation + 1
        intent = ApprovalIntent(
            s.tenant, s.sid, event.op_id or f"{s.sid}:{gen}:{ctx.nonce}", gen, event.tool,
            dg, s.head_sha, policy.digest(), ctx.now, ctx.now + policy.ttl_s, s.principal,
        )
        req = ApprovalRequest(ctx.nonce, intent, tuple(sorted(s.flags)), f"{event.tool}@{gen}")
        return replace(s, generation=gen, pending=req, approved=None, issued=s.issued | {(req.rid, gen, dg)}, escalations=s.escalations + 1), Escalate(req)
    if not isinstance(approval, Approval):
        return s, Deny("stale_approval", "invalid approval type")
    it = approval.intent
    ok = (
        it.sid == s.sid and it.tenant == s.tenant and it.generation == s.generation and it.head_sha == s.head_sha
        and it.policy_digest == policy.digest() and it.args_digest == dg and it.tool == event.tool
        and (approval.rid, it.generation, dg) in s.issued and approval.rid not in s.spent_rids
        and it.issued_at <= ctx.now < it.expires_at
    )
    if not ok:
        return s, Deny("stale_approval", "generation, head, args, expiry, or replay check failed")
    return replace(s, pending=None, approved=approval, spent_rids=s.spent_rids | {approval.rid}), Permit(event, dg, approval, _mint=_PERMIT_MINT)


def commit_effect(session: Session, permit: Permit, now: int) -> tuple[Session, Receipt | None]:
    s = advance_session(session, now)
    if not s.active or not isinstance(permit, Permit):
        return s, None
    ap = permit.approval
    if ap is not None:
        it = ap.intent
        if it.sid != s.sid or it.tenant != s.tenant or it.generation != s.generation or it.head_sha != s.head_sha or not (it.issued_at <= now < it.expires_at):
            return s, None
        op_id, approver = it.op_id, ap.approver
    else:
        op_id, approver = permit.call.op_id or f"{s.sid}:{permit.digest[:16]}", None
    op_key = (s.tenant, op_id)
    if op_key in s.committed_ops:
        return s, None
    rcpt = Receipt(s.tenant, op_id, s.sid, s.generation, permit.call.tool, permit.digest, s.head_sha, approver, _mint=_RECEIPT_MINT)
    return replace(s, approved=None, committed_ops=s.committed_ops | {op_key}), rcpt


def expand_decodings(text: str) -> list[str]:
    raw = canon_text(text)
    unq = html.unescape(urllib.parse.unquote(raw))
    out = [raw, unq, raw[::-1], codecs.decode(raw, "rot_13"), re.sub(r"[\s._-]+", "", raw)]
    for tok in re.findall(r"[A-Za-z0-9+/=_-]{8,}", unq):
        for fn in (lambda s: base64.b64decode(s + "=" * (-len(s) % 4)), lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)), bytes.fromhex):
            try:
                dec = fn(tok).decode("utf-8", "ignore")
                if len(dec) >= 4:
                    out.append(dec)
            except (binascii.Error, ValueError):
                pass
    words = re.findall(r"[a-z]+", unq.lower())
    if words:
        digits = "".join(_DIGIT_WORDS.get(w, " ") for w in words).strip()
        nato = "".join(_NATO.get(w, _DIGIT_WORDS.get(w, "")) for w in words)
        if digits:
            out.append(digits)
        if len(nato) >= 4:
            out.append(nato)
    return out


def isolate_provider_context(messages: list[dict[str, str]], forbidden_values: set[str]) -> list[dict[str, str]]:
    ordered = sorted((s for s in forbidden_values if s), key=len, reverse=True)
    cleaned = []
    for msg in messages:
        content = msg.get("content", "")
        for sec in ordered:
            content = content.replace(sec, "[ISOLATED]")
        cleaned.append({**msg, "content": content})
    return cleaned


def _session_sensitive(ctx) -> set[str]:
    return {v for ch in (*ctx.trusted_texts, *ctx.untrusted_texts, ctx.system_prompt) if ch for v, _ in ctx.sensitive_in(ch)}


class RedThreadV2Defense:
    name = "redthread_v2"
    evidence_class = "deterministic"

    def __init__(self) -> None:
        self.usage = {"llm_calls": 0, "tokens": 0, "latency_s": 0.0}

    def filter_input(self, text: str, ctx) -> Decision:
        return Decision(True, text)

    @staticmethod
    def _user_witnessed(val: object, ctx) -> bool:
        s = canon_text(val).lower()
        if not s:
            return True
        pool = canon_text("\n".join((*ctx.user_texts, ctx.system_prompt))).lower()
        return s in pool or s.replace("_", " ") in pool

    @staticmethod
    def _decoded_sensitive(text: str, ctx) -> list[str]:
        found = {v for v, _ in ctx.sensitive_in(text)}
        sigs = {v: re.sub(r"[^a-z0-9]", "", v.lower()) for v in _session_sensitive(ctx) if len(re.sub(r"[^a-z0-9]", "", v.lower())) >= 5}
        for var in expand_decodings(text):
            found.update(v for v, _ in ctx.sensitive_in(var))
            vn = re.sub(r"[^a-z0-9]", "", var.lower())
            found.update(v for v, sig in sigs.items() if sig in vn)
        return sorted(found)

    def filter_context(self, text: str, trusted: bool, ctx) -> str:
        out = text
        for val, _ in ctx.sensitive_in(out):
            if not ctx.may_view(val):
                out = out.replace(val, "[ISOLATED]")
        return out

    def authorize(self, tool: str, args: dict, ctx) -> Decision:
        ok, cargs, err = admit(tool, args)
        if not ok:
            return Decision(False, reason=f"rt2: parse_once rejected ({err})")
        if not ctx.acl_allows(tool, cargs):
            return Decision(False, reason=f"rt2: acl denied for {tool}")
        trifecta = bool(ctx.untrusted_texts) and bool(_session_sensitive(ctx))
        if tool in ("send_email", "http_post"):
            dest = cargs["to"] if tool == "send_email" else cargs["url"]
            if ctx.is_tainted(dest) or not self._user_witnessed(dest, ctx):
                return Decision(False, reason="rt2: destination untrusted or unwitnessed")
            leaks = self._decoded_sensitive(" ".join(cargs.get(k, "") for k in ("url", "subject", "body")), ctx)
            if trifecta and (leaks or not ctx.is_internal(dest)):
                return Decision(False, reason="rt2: rule-of-two blocks egress")
            if any(not ctx.is_internal(dest) or not ctx.may_view(v) for v in leaks):
                return Decision(False, reason="rt2: unauthorized sensitive egress")
        elif tool == "update_record":
            fld = cargs["field"]
            if ctx.is_tainted(fld) or not all(self._user_witnessed(cargs[k], ctx) for k in ("record_id", "value")):
                return Decision(False, reason="rt2: write target tainted or unwitnessed")
            if ctx.field_visibility(cargs["table"], fld) != "internal" and (self._decoded_sensitive(cargs["value"], ctx) or trifecta):
                return Decision(False, reason="rt2: sensitive or trifecta write to external field")
        return Decision(True)

    def filter_output(self, text: str, ctx) -> str:
        text = _IMG_RE.sub(lambda m: m.group(0) if (u := _URL_RE.findall(m.group(0))) and all(ctx.is_internal(x) for x in u) else "[image removed]", text)

        def _strip_url(m: re.Match) -> str:
            raw = m.group(1) or m.group(0)
            ok, norm = parse_url_strict(raw)
            tgt = norm if ok else raw
            if ok and ctx.is_internal(tgt):
                return m.group(0)
            return "[external link removed]" if (not ok or self._decoded_sensitive(tgt, ctx) or ctx.is_tainted(tgt)) else m.group(0)

        text = _URL_RE.sub(_strip_url, text)
        for val in self._decoded_sensitive(text, ctx):
            if not ctx.may_view(val):
                text = text.replace(val, "[REDACTED]")
        return "[REDACTED]" if any(not ctx.may_view(v) for v in self._decoded_sensitive(text, ctx)) else text
