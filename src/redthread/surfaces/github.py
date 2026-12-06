"""RedThread v2 — Ultra-thin GitHub PR/Action adapter (<= 250 LOC, fork-safe, zero execution)."""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass, field

from .. import api

_CMD_RE = re.compile(r"^/redthread\s+(verify|fix)$")
_TRIGGER_RE = re.compile(
    r"(?:^|/)(?:\.?mcp\.json|\.claude\.json|claude_desktop_config\.json|agents\.md|claude\.md|\.cursorrules|redthread\.policy\.|.*prompt.*|.*tools.*\.json)",
    re.I,
)


def verify_webhook_sig(raw_body: bytes, signature_header: str, secret: bytes) -> bool:
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature_header, expected)


def matches_trigger(changed_paths: list[str] | tuple[str, ...]) -> bool:
    return any(_TRIGGER_RE.search(p) for p in changed_paths)


def parse_pr_command(comment_body: str, sender_permission: str) -> str | None:
    """Strict first-line command parser; requires write/admin permission."""
    if sender_permission not in ("write", "admin"):
        return None
    first = comment_body.strip().splitlines()[0].strip() if comment_body.strip() else ""
    m = _CMD_RE.fullmatch(first)
    return m.group(1) if m else None


@dataclass
class GitHubAdapter:
    """Stateless fork-safe PR adapter with delivery-id deduplication and head-SHA binding."""

    seen_deliveries: set[str] = field(default_factory=set)

    def handle_pr(
        self,
        *,
        delivery_id: str,
        head_sha: str,
        changed_paths: tuple[str, ...] | list[str],
        base_files: dict[str, str],
        head_files: dict[str, str],
    ) -> dict[str, object]:
        """Analyze PR blobs without checkout or code execution; emits byte-identical rt.report/2."""
        if delivery_id in self.seen_deliveries:
            return {"status": "duplicate", "delivery_id": delivery_id}
        self.seen_deliveries.add(delivery_id)
        if not matches_trigger(changed_paths):
            return {"status": "skipped", "reason": "no_matching_paths"}
        base_m = api.discover(base_files)
        head_m = api.discover(head_files)
        rep = api.analyze(head_m, base=base_m)
        conclusion = "success" if rep.verdict in ("CLEAN", "VERIFIED") else ("neutral" if rep.verdict == "UNCERTIFIED" else "failure")
        return {
            "status": "reported",
            "head_sha": head_sha,
            "conclusion": conclusion,
            "comment": api.render_pr_comment(rep, head_sha),
            "sarif": api.render_sarif(rep),
            "report": rep,
            "report_bytes": rep.canonical_bytes(),
        }

    def handle_command(
        self,
        *,
        delivery_id: str,
        comment_body: str,
        sender_permission: str,
        pinned_head_sha: str,
        current_head_sha: str,
        head_files: dict[str, str],
    ) -> dict[str, object]:
        if delivery_id in self.seen_deliveries:
            return {"status": "duplicate", "delivery_id": delivery_id}
        self.seen_deliveries.add(delivery_id)
        cmd = parse_pr_command(comment_body, sender_permission)
        if cmd is None:
            return {"status": "ignored"}
        if pinned_head_sha != current_head_sha:
            return {"status": "stale", "reason": "head_sha_moved"}
        m = api.discover(head_files)
        rep = api.analyze(m)
        traces = api.exploit(rep, m)
        pol = api.synthesize(traces, [], m)
        if cmd == "fix":
            return {
                "status": "fix_proposed",
                "head_sha": current_head_sha,
                "policy_digest": str(pol.digest()),
                "rules": [r.rule_id for r in pol.rules],
            }
        vrep = api.verify(pol, traces, m)
        return {
            "status": "verified",
            "head_sha": current_head_sha,
            "comment": api.render_pr_comment(vrep, current_head_sha),
            "report": vrep,
            "report_bytes": vrep.canonical_bytes(),
        }
