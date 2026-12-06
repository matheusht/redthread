"""RedThread v2 — Ultra-thin Slack approval adapter (<= 250 LOC, single-use only, no policy widening)."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field

from .. import api


def verify_slack_signature(raw_body: bytes, timestamp: int, signature: str, secret: bytes, now: int) -> bool:
    """Verify Slack v0 HMAC signature over raw bytes with 300s replay window."""
    if abs(now - timestamp) > 300 or not signature.startswith("v0="):
        return False
    base = f"v0:{timestamp}:".encode("ascii") + raw_body
    expected = "v0=" + hmac.new(secret, base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


@dataclass
class SlackAdapter:
    """Single-use, arg/gen-bound approval transport; CANNOT widen standing policy."""

    signing_secret: bytes
    approval_key: bytes
    approvers: frozenset[str]
    allowed_team: str
    allowed_channel: str
    pending: dict[str, api.ApprovalRequest] = field(default_factory=dict)
    decided: dict[str, str] = field(default_factory=dict)

    def post_card(self, req: api.ApprovalRequest) -> dict[str, object]:
        """Store request server-side by opaque rid and render escaped Block Kit card."""
        self.pending[req.rid] = req
        return api.render_slack_blocks(req)

    def handle_interaction(
        self,
        *,
        raw_body: bytes,
        timestamp: int,
        signature: str,
        now: int,
        team_id: str,
        channel_id: str,
        user_id: str,
        rid: str,
        approved: bool,
    ) -> dict[str, object]:
        """Verify Slack signature, enforce channel/team + CAS first-decision, mint single-use Approval."""
        if not verify_slack_signature(raw_body, timestamp, signature, self.signing_secret, now):
            return {"status": "rejected", "reason": "bad_slack_signature"}
        if team_id != self.allowed_team or channel_id != self.allowed_channel:
            return {"status": "rejected", "reason": "wrong_channel_or_team"}
        if rid in self.decided:
            return {"status": "already_decided", "prior": self.decided[rid]}
        if user_id not in self.approvers:
            return {"status": "rejected", "reason": "not_approver"}
        req = self.pending.get(rid)
        if req is None:
            return {"status": "rejected", "reason": "unknown_request"}
        signed = api.sign_decision(req, user_id, approved, self.approval_key)
        res = api.resolve(req, signed, self.approval_key, self.approvers, now)
        if isinstance(res, api.Approval):
            self.pending.pop(rid, None)
            self.decided[rid] = f"approved:{user_id}"
            return {"status": "approved", "approval": res}
        if not approved:
            self.pending.pop(rid, None)
            self.decided[rid] = f"denied:{user_id}"
            return {"status": "denied", "reason": res}
        return {"status": "rejected", "reason": res}

    @staticmethod
    def report_from_files(files: dict[str, str], base_files: dict[str, str] | None = None) -> tuple[api.Report, bytes]:
        """Emit byte-identical rt.report/2 for incident digest parity across surfaces."""
        head_m = api.discover(files)
        base_m = api.discover(base_files) if base_files is not None else None
        rep = api.analyze(head_m, base=base_m)
        return rep, rep.canonical_bytes()
