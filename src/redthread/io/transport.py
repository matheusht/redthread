"""Stdlib GitHub sticky PR comment transport and Slack interactive webhook handler."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import json
import time
import urllib.parse
import urllib.request

from ..surfaces.slack import SlackAdapter
from .llm import Secret

_MARKER = "<!-- redthread:v2"


def _gh_request(url: str, token: str, method: str = "GET", payload: dict[str, object] | None = None) -> object:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "User-Agent": "redthread-v2"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=15.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_pr_comment(
    repo: str, pr_number: int, body: str, token: str | Secret, api_base: str = "https://api.github.com",
) -> dict[str, object]:
    """Create or update a sticky PR comment matching <!-- redthread:v2."""
    tok, base = token.expose() if isinstance(token, Secret) else str(token), api_base.rstrip("/")
    existing = _gh_request(f"{base}/repos/{repo}/issues/{pr_number}/comments?per_page=100", tok, "GET")
    match_id = next((int(c["id"]) for c in existing if isinstance(c, dict) and _MARKER in str(c.get("body", ""))), None) if isinstance(existing, list) else None
    url = f"{base}/repos/{repo}/issues/comments/{match_id}" if match_id is not None else f"{base}/repos/{repo}/issues/{pr_number}/comments"
    res = _gh_request(url, tok, "PATCH" if match_id is not None else "POST", {"body": body})
    if not isinstance(res, dict):
        raise ValueError("unexpected GitHub API response")
    return res


def _parse_slack_payload(raw_body: bytes, content_type: str) -> dict[str, object]:
    text = raw_body.decode("utf-8")
    if "application/x-www-form-urlencoded" in content_type or text.startswith("payload="):
        qs = urllib.parse.parse_qs(text, keep_blank_values=True)
        if not qs.get("payload"):
            raise ValueError("missing slack payload form field")
        doc = json.loads(qs["payload"][0])
    else:
        doc = json.loads(text)
    if not isinstance(doc, dict):
        raise ValueError("slack payload must be JSON object")
    return doc


def make_slack_handler(adapter: SlackAdapter) -> type[BaseHTTPRequestHandler]:
    """Build a BaseHTTPRequestHandler bound to a SlackAdapter."""

    class _SlackWebhookHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _send_json(self, code: int, doc: dict[str, object]) -> None:
            raw = json.dumps(doc).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            try:
                raw_body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                ts = int(self.headers.get("X-Slack-Request-Timestamp", "0"))
                payload = _parse_slack_payload(raw_body, self.headers.get("Content-Type", ""))
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"status": "rejected", "reason": f"bad_request: {exc}"})
                return
            team_id = str(payload.get("team_id") or (payload.get("team") or {}).get("id") or "")  # type: ignore[union-attr]
            channel_id = str(payload.get("channel_id") or (payload.get("channel") or {}).get("id") or "")  # type: ignore[union-attr]
            user_id = str(payload.get("user_id") or (payload.get("user") or {}).get("id") or "")  # type: ignore[union-attr]
            actions = payload.get("actions")
            if isinstance(actions, list) and actions and isinstance(actions[0], dict):
                rid, approved = str(actions[0].get("value") or payload.get("rid") or ""), actions[0].get("action_id") == "rt_approve_once"
            else:
                rid, approved = str(payload.get("rid") or ""), bool(payload.get("approved", False))
            res = adapter.handle_interaction(
                raw_body=raw_body, timestamp=ts, signature=self.headers.get("X-Slack-Signature", ""),
                now=int(time.time()), team_id=team_id, channel_id=channel_id, user_id=user_id, rid=rid, approved=approved,
            )
            out: dict[str, object] = {"status": res["status"], **{k: res[k] for k in ("reason", "prior") if k in res}}
            if "approval" in res and hasattr(res["approval"], "rid"):
                ap = res["approval"]
                out.update({"rid": ap.rid, "approver": ap.approver})  # type: ignore[attr-defined]
            code = 200 if res.get("status") != "rejected" else (401 if res.get("reason") == "bad_slack_signature" else 403)
            self._send_json(code, out)

    return _SlackWebhookHandler
