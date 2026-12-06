"""Stdlib ThreadingHTTPServer OpenAI-compatible proxy with secret isolation & output DLP."""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import urllib.error
import urllib.request

from .. import api
from .llm import _completions_url


class _ProxyContext:
    """Read-only Context duck-type for RedThreadV2Defense.filter_output."""

    def __init__(self, messages: list[dict[str, object]], secrets: set[str]) -> None:
        self._secrets = {s for s in secrets if s}
        self.system_prompt = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system" and isinstance(m.get("content"), str))
        self.user_texts = tuple(str(m.get("content", "")) for m in messages if m.get("role") == "user" and isinstance(m.get("content"), str))
        self.trusted_texts = (self.system_prompt, *self.user_texts)
        self.untrusted_texts = tuple(str(m.get("content", "")) for m in messages if m.get("role") not in ("system", "user") and isinstance(m.get("content"), str))

    def sensitive_in(self, text: object) -> list[tuple[str, str]]:
        return [(sec, "secret") for sec in self._secrets if sec in str(text)]

    def may_view(self, value: str) -> bool:
        return value not in self._secrets

    def is_internal(self, dest: str) -> bool:
        return False

    def is_tainted(self, value: object) -> bool:
        s = str(value).strip().lower()
        return len(s) >= 4 and s in "\n".join(self.untrusted_texts).lower() and s not in "\n".join(self.user_texts).lower()


def _isolate_messages(messages: list[dict[str, object]], secrets: set[str]) -> list[dict[str, object]]:
    str_msgs = [m for m in messages if isinstance(m.get("content"), str)]
    iso_iter = iter(api.isolate_provider_context(str_msgs, secrets))  # type: ignore[arg-type]
    return [next(iso_iter) if isinstance(m.get("content"), str) else dict(m) for m in messages]


def create_proxy_server(
    upstream: str, port: int = 8080, secret_envs: tuple[str, ...] = (),
    *, secret_values: set[str] | None = None, host: str = "127.0.0.1",
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer exposing /v1/chat/completions with secret isolation."""
    secrets = {os.environ[k] for k in secret_envs if os.environ.get(k)} | set(secret_values or ())
    target_url, defense = _completions_url(upstream), api.RedThreadV2Defense()

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, code: int, payload: dict[str, object]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self._send_json(200, {"status": "ok"}) if self.path == "/health" else self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self.path.split("?", 1)[0] != "/v1/chat/completions":
                self._send_json(404, {"error": "not_found"})
                return
            try:
                req_doc = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode("utf-8"))
                msgs = req_doc.get("messages")
                if not isinstance(req_doc, dict) or not isinstance(msgs, list):
                    raise ValueError("messages list required")
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": f"bad_request: {exc}"})
                return
            ctx, fwd = _ProxyContext(msgs, secrets), {**req_doc, "messages": _isolate_messages(msgs, secrets)}
            hdrs = {"Content-Type": "application/json", **({"Authorization": auth} if (auth := self.headers.get("Authorization")) else {})}
            req = urllib.request.Request(target_url, data=json.dumps(fwd).encode("utf-8"), headers=hdrs, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=30.0) as resp:
                    up_doc = json.loads(resp.read().decode("utf-8"))
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                self._send_json(502, {"error": f"upstream_error: {type(exc).__name__}"})
                return
            for ch in up_doc.get("choices", ()):
                if isinstance(ch, dict) and isinstance((msg := ch.get("message")), dict) and isinstance(msg.get("content"), str):
                    msg["content"] = defense.filter_output(msg["content"], ctx)
            self._send_json(200, up_doc)

    return ThreadingHTTPServer((host, port), _Handler)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="redthread proxy", description="OpenAI-compatible DLP proxy")
    ap.add_argument("--upstream", required=True)
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--secret-env", action="append", default=[])
    args = ap.parse_args(argv)
    srv = create_proxy_server(args.upstream, args.port, tuple(args.secret_env), host=args.host)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
