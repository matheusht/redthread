"""Live stdio JSON-RPC 2.0 MCP broker with tool pinning and Rule-of-Two gating."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import secrets
import subprocess
import sys
import threading
import time
from typing import IO, Callable

from .. import api
from .store import ReceiptStore

_SENS = ("secret", "password", "token", "credential", "private", "ssn", "salary", "salaries", "db", "sql", "file", "env", "gmail", "email", "vault", "sensitive")
_UNTR = ("fetch", "web", "http", "url", "search", "issue", "email", "mail", "message", "channel", "doc", "read", "untrusted", "external", "scrape", "browse", "comment", "slack", "github")
_EXT = ("send", "post", "http", "webhook", "upload", "publish", "email", "slack", "comment", "external", "egress", "exfil", "fetch")
_INT = ("write", "update", "delete", "edit", "put", "create", "exec", "shell")


def _tool_spec_from_mcp(item: dict[str, object]) -> api.ToolSpec:
    name = str(item.get("name", ""))
    schema = item.get("inputSchema")
    props = schema.get("properties") if isinstance(schema, dict) else {}
    params = tuple(sorted(str(k) for k in props)) if isinstance(props, dict) else ()
    ann = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}
    blob = f"{name} {item.get('description', '')}".lower()
    raw_reads = item.get("reads")
    if isinstance(raw_reads, list):
        reads = frozenset(r for r in raw_reads if r in ("untrusted", "sensitive"))
    else:
        rset = {*(("sensitive",) if any(k in blob for k in _SENS) else ()),
                *(("untrusted",) if any(k in blob for k in _UNTR) or ann.get("openWorldHint") is True else ())}
        reads = frozenset(rset)
    raw_eff = item.get("effect")
    if raw_eff in ("none", "internal", "external"):
        eff = raw_eff
    elif ann.get("readOnlyHint") is True:
        eff = "none"
    elif any(k in blob for k in _EXT) or ann.get("openWorldHint") is True:
        eff = "external"
    elif any(k in blob for k in _INT) or ann.get("destructiveHint") is True:
        eff = "internal"
    else:
        eff = "none"
    return api.ToolSpec(name, params, reads, eff, api.sha256_hex(api.canonical_json(item))[:16])  # type: ignore[arg-type]


def _rpc_err(req_id: object, code: int, msg: str) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": msg}}


def _result_text(result: object) -> str:
    if isinstance(result, dict) and isinstance(result.get("content"), list):
        parts = [str(c.get("text", "")) for c in result["content"] if isinstance(c, dict) and "text" in c]
        if parts:
            return "\n".join(parts)
    return json.dumps(result, sort_keys=True) if result is not None else ""


def _tty_approve(req: api.ApprovalRequest) -> bool:
    try:
        with open("/dev/tty", "r+", encoding="utf-8") as tty:
            tty.write(f"[redthread] Approve {req.intent.tool} args={req.intent.args_digest[:16]} rid={req.rid}? [y/N]: ")
            tty.flush()
            return tty.readline().strip().lower() in ("y", "yes")
    except OSError:
        return False


def _send(stream: IO[bytes], data: bytes | dict[str, object], lock: threading.Lock | None = None) -> None:
    raw = data if isinstance(data, bytes) else (json.dumps(data, separators=(",", ":")) + "\n").encode("utf-8")
    if lock is not None:
        with lock:
            stream.write(raw)
            stream.flush()
    else:
        stream.write(raw)
        stream.flush()


def proxy_streams(
    client_in: IO[bytes], client_out: IO[bytes], upstream_in: IO[bytes], upstream_out: IO[bytes],
    *, policy: api.Policy | None = None, store: ReceiptStore | None = None,
    interactive: bool = False, approve_cb: Callable[[api.ApprovalRequest], bool] | None = None,
    principal: str = "agent", approver: str = "operator", approval_key: bytes | None = None,
) -> None:
    """Relay and enforce JSON-RPC 2.0 MCP messages between client and upstream streams."""
    pol, key = policy or api.Policy(), approval_key or secrets.token_bytes(32)
    sess = api.Session(api.SessionId(f"mcp-{secrets.token_hex(4)}"), principal)
    if store is not None:
        sess = replace(sess, spent_rids=frozenset(store.spent_rids), committed_ops=frozenset(store.committed_ops))
    manifest, pinned = api.Manifest("mcp-proxy", ()), None
    pending_list: set[object] = set()
    pending_calls: dict[object, api.Permit] = {}
    cv, out_lock = threading.Condition(), threading.Lock()
    call_seq = 0

    def relay_upstream() -> None:
        nonlocal sess, manifest, pinned
        try:
            while (raw := upstream_out.readline()):
                try:
                    msg = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    _send(client_out, raw, out_lock)
                    continue
                rid = msg.get("id")
                with cv:
                    if rid in pending_list and "result" in msg:
                        pending_list.discard(rid)
                        tools = (msg.get("result") or {}).get("tools", [])
                        specs = tuple(_tool_spec_from_mcp(t) for t in tools if isinstance(t, dict) and "name" in t)
                        if pinned is None:
                            pinned, manifest = api.pin_tools(specs), api.Manifest("mcp-proxy", specs)
                        elif (drift := api.verify_tool_pins(pinned, specs)):
                            cv.notify_all()
                            _send(client_out, _rpc_err(rid, -32003, f"tool schema drift detected: {', '.join(drift)}"), out_lock)
                            continue
                        cv.notify_all()
                    elif rid in pending_calls:
                        permit = pending_calls.pop(rid)
                        if "result" in msg:
                            now = max(sess.now, int(time.time()))
                            sess, _ = api.gate(sess, api.ToolResult(permit.call.tool, _result_text(msg.get("result")), trusted=False), manifest, pol, api.Ctx(now, secrets.token_hex(4)))
                            sess, rcpt = api.commit_effect(sess, permit, now)
                            if rcpt is not None and store is not None:
                                store.append(rcpt, rid=permit.approval.rid if permit.approval else None)
                        cv.notify_all()
                _send(client_out, raw, out_lock)
        finally:
            with cv:
                pending_list.clear()
                pending_calls.clear()
                cv.notify_all()

    reader = threading.Thread(target=relay_upstream, daemon=True)
    reader.start()
    try:
        while (raw := client_in.readline()):
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                _send(upstream_in, raw)
                continue
            method, req_id = msg.get("method"), msg.get("id")
            if method == "tools/list" and req_id is not None:
                with cv:
                    while pending_list or pending_calls:
                        cv.wait(timeout=5.0)
                    pending_list.add(req_id)
                _send(upstream_in, raw)
                continue
            if method == "tools/call" and req_id is not None:
                params = msg.get("params") or {}
                raw_args = params.get("arguments") or {}
                if not isinstance(raw_args, dict):
                    _send(client_out, _rpc_err(req_id, -32003, "bad_args: arguments must be object"), out_lock)
                    continue
                args_t = tuple(sorted((str(k), v if isinstance(v, str) else json.dumps(v, sort_keys=True)) for k, v in raw_args.items()))
                with cv:
                    while pending_list or pending_calls:
                        cv.wait(timeout=5.0)
                    call_seq += 1
                    now = max(sess.now, int(time.time()))
                    call = api.ToolCall(str(params.get("name", "")), args_t, op_id=f"{sess.sid}:{call_seq}:{req_id}")
                    sess, verdict = api.gate(sess, call, manifest, pol, api.Ctx(now, secrets.token_hex(8)))
                    if isinstance(verdict, api.Escalate) and interactive and (approve_cb or _tty_approve)(verdict.request):
                        app_set = pol.approvers or frozenset({approver})
                        signer = approver if approver in app_set and approver != principal else next((a for a in sorted(app_set) if a != principal), approver)
                        ap = api.resolve(verdict.request, api.sign_decision(verdict.request, signer, True, key), key, app_set, now)
                        if isinstance(ap, api.Approval):
                            sess, verdict = api.gate(sess, call, manifest, pol, api.Ctx(now, secrets.token_hex(8)), approval=ap)
                    if isinstance(verdict, api.Permit):
                        pending_calls[req_id] = verdict
                        _send(upstream_in, raw)
                        continue
                err_msg = f"{verdict.reason}: {verdict.detail}" if isinstance(verdict, api.Deny) and verdict.detail else (verdict.reason if isinstance(verdict, api.Deny) else "escalation_required")
                _send(client_out, _rpc_err(req_id, -32003, err_msg), out_lock)
                continue
            with cv:
                while pending_list or pending_calls:
                    cv.wait(timeout=5.0)
            _send(upstream_in, raw)
    finally:
        try:
            upstream_in.close()
        except OSError:
            pass
        reader.join(timeout=5.0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="redthread guard", description="Live stdio MCP security broker")
    ap.add_argument("--policy", type=str, default=None)
    ap.add_argument("--store", type=str, default=None)
    ap.add_argument("--interactive", action="store_true")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)
    cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
    if not cmd:
        ap.error("upstream command required after --")
    pol = api.policy_from_dict(json.loads(open(args.policy, encoding="utf-8").read())) if args.policy else api.Policy()
    store = ReceiptStore(args.store) if args.store else None
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proxy_streams(sys.stdin.buffer, sys.stdout.buffer, proc.stdin, proc.stdout, policy=pol, store=store, interactive=args.interactive)
    finally:
        if proc.poll() is None:
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=3.0)
    return int(proc.returncode or 0)
