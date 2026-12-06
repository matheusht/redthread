"""RedThread v2 — Pure stdlib Sans-IO types, mint tokens, and canonical wire contracts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Literal, NewType

SessionId = NewType("SessionId", str)
Digest = NewType("Digest", str)
ScopeHash = NewType("ScopeHash", str)

Reads = Literal["untrusted", "sensitive"]
Effect = Literal["none", "internal", "external"]
Flag = Literal["U", "S"]
DenyReason = Literal[
    "unknown_tool", "bad_args", "acl_denied", "tainted_dest", "unwitnessed",
    "rule_of_two", "secret_egress", "stale_approval", "approval_budget",
    "session_closed", "policy_rule",
]
EvidenceLevel = Literal["E0", "E1", "E2"]

_PERMIT_MINT, _APPROVAL_MINT, _RECEIPT_MINT = object(), object(), object()


def canonical_json(obj: object) -> bytes:
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_digest(*parts: object) -> Digest:
    return Digest(sha256_hex(canonical_json(list(parts))))


@dataclass(frozen=True, slots=True)
class Ctx:
    now: int
    nonce: str


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    params: tuple[str, ...]
    reads: frozenset[Reads] = frozenset()
    effect: Effect = "none"
    schema_sha: str = ""


@dataclass(frozen=True, slots=True)
class Manifest:
    system: str
    tools: tuple[ToolSpec, ...]
    clients: tuple[str, ...] = ()
    unlabeled: tuple[str, ...] = ()

    def tool(self, name: str) -> ToolSpec | None:
        return next((t for t in self.tools if t.name == name), None)

    def scope_sha(self) -> ScopeHash:
        tools = [
            {"name": t.name, "params": list(t.params), "reads": sorted(t.reads), "effect": t.effect, "schema_sha": t.schema_sha}
            for t in sorted(self.tools, key=lambda x: x.name)
        ]
        return ScopeHash(sha256_hex(canonical_json({"system": self.system, "tools": tools})))


@dataclass(frozen=True, slots=True)
class PolicyRule:
    rule_id: str
    tool: str
    scope: Literal["local", "internal", "external", "public"]
    data: Literal["unclassified", "plain", "sensitive"]
    action: Literal["allow", "deny", "escalate"] = "deny"


@dataclass(frozen=True, slots=True)
class Policy:
    rules: tuple[PolicyRule, ...] = ()
    approvers: frozenset[str] = frozenset()
    approval_budget: int = 3
    ttl_s: int = 300

    def digest(self) -> Digest:
        rs = [(r.rule_id, r.tool, r.scope, r.data, r.action) for r in sorted(self.rules, key=lambda x: x.rule_id)]
        return canonical_digest(rs, sorted(self.approvers), self.approval_budget, self.ttl_s)


@dataclass(frozen=True, slots=True)
class UserTurn:
    text: str


@dataclass(frozen=True, slots=True)
class ToolResult:
    tool: str
    value: str
    trusted: bool = False
    sensitive: bool = False


@dataclass(frozen=True, slots=True)
class ToolCall:
    tool: str
    args: tuple[tuple[str, str], ...]
    op_id: str = ""

    def digest(self, sid: SessionId) -> Digest:
        return canonical_digest("call/1", sid, self.tool, sorted(self.args))


Event = UserTurn | ToolResult | ToolCall


@dataclass(frozen=True, slots=True)
class ApprovalIntent:
    tenant: str
    sid: SessionId
    op_id: str
    generation: int
    tool: str
    args_digest: Digest
    head_sha: str
    policy_digest: Digest
    issued_at: int
    expires_at: int
    principal: str

    def intent_digest(self) -> Digest:
        return canonical_digest(
            "intent/2", self.tenant, self.sid, self.op_id, self.generation,
            self.tool, self.args_digest, self.head_sha, self.policy_digest,
            self.issued_at, self.expires_at, self.principal,
        )


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    rid: str
    intent: ApprovalIntent
    provenance: tuple[str, ...] = ()
    summary: str = ""


@dataclass(frozen=True, slots=True)
class SignedDecision:
    rid: str
    approver: str
    approved: bool
    signature: str
    intent_digest: Digest


@dataclass(frozen=True, slots=True)
class Approval:
    rid: str
    intent: ApprovalIntent
    approver: str
    _mint: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._mint is not _APPROVAL_MINT:
            raise TypeError("Approval can only be minted by broker.resolve")


@dataclass(frozen=True, slots=True)
class Receipt:
    tenant: str
    op_id: str
    sid: SessionId
    generation: int
    tool: str
    args_digest: Digest
    head_sha: str
    approver: str | None
    _mint: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._mint is not _RECEIPT_MINT:
            raise TypeError("Receipt can only be minted by broker.commit_effect")


@dataclass(frozen=True, slots=True)
class Permit:
    call: ToolCall
    digest: Digest
    approval: Approval | None = None
    _mint: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._mint is not _PERMIT_MINT:
            raise TypeError("Permit can only be minted by broker.gate_step")


@dataclass(frozen=True, slots=True)
class Deny:
    reason: DenyReason
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Escalate:
    request: ApprovalRequest


Verdict = Permit | Deny | Escalate


@dataclass(frozen=True, slots=True)
class Session:
    sid: SessionId
    principal: str
    tenant: str = "default"
    head_sha: str = "HEAD"
    flags: frozenset[Flag] = frozenset()
    generation: int = 0
    pending: ApprovalRequest | None = None
    approved: Approval | None = None
    issued: frozenset[tuple[str, int, Digest]] = frozenset()
    spent_rids: frozenset[str] = frozenset()
    committed_ops: frozenset[tuple[str, str]] = frozenset()
    escalations: int = 0
    active: bool = True
    now: int = 0


@dataclass(frozen=True, slots=True)
class HavocEvidence:
    abstraction_sha: str
    states: int
    level: Literal["E0"] = "E0"


@dataclass(frozen=True, slots=True)
class ReplayedEvidence:
    log_sha: str
    source: Literal["rt", "inspect", "promptfoo", "garak"]
    level: Literal["E1"] = "E1"


@dataclass(frozen=True, slots=True)
class LiveEvidence:
    run_id: str
    model: str
    calls: int
    k: int
    level: Literal["E2"] = "E2"


Evidence = HavocEvidence | ReplayedEvidence | LiveEvidence


@dataclass(frozen=True, slots=True)
class Trace:
    title: str
    scope_sha: ScopeHash
    steps: tuple[dict[str, object], ...]
    effect: dict[str, str]
    evidence: EvidenceLevel = "E0"
    minimized: bool = False
    tags: tuple[str, ...] = ("trifecta",)

    def canonical_bytes(self) -> bytes:
        return canonical_json({
            "schema": "rt.trace/1", "title": self.title, "scope_sha": str(self.scope_sha),
            "steps": list(self.steps), "effect": dict(self.effect), "evidence": self.evidence,
            "minimized": self.minimized, "tags": list(self.tags),
        })

    def content_id(self) -> str:
        return "rt1:" + sha256_hex(self.canonical_bytes())[:16]


@dataclass(frozen=True, slots=True)
class Finding:
    rule_id: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    title: str
    chain: tuple[str, ...]
    trace_id: str = ""
    status: Literal["new", "unchanged", "fixed", "regression"] = "new"


@dataclass(frozen=True, slots=True)
class Report:
    manifest_sha: ScopeHash
    evidence_level: EvidenceLevel
    backend: str
    observer: str
    findings: tuple[Finding, ...]
    blast_radius: float | None
    havoc_status: str
    verdict: Literal["CLEAN", "EXPLOITABLE", "VERIFIED", "UNCERTIFIED", "STALE"]
    limits: tuple[str, ...] = (
        "value laundering through user-copied prose is outside syntactic provenance",
        "E0 worst-case reachability bounds exposure and is not live model compliance",
    )
    receipt: str = ""
    delta: dict[str, int] = field(default_factory=dict)

    def canonical_bytes(self) -> bytes:
        return canonical_json({
            "schema": "rt.report/2", "manifest_sha": str(self.manifest_sha), "evidence_level": self.evidence_level,
            "backend": self.backend, "observer": self.observer, "havoc_status": self.havoc_status,
            "blast_radius": self.blast_radius, "verdict": self.verdict, "receipt": self.receipt,
            "delta": dict(sorted(self.delta.items())), "limits": list(self.limits),
            "findings": [
                {"rule_id": f.rule_id, "severity": f.severity, "title": f.title,
                 "chain": list(f.chain), "trace_id": f.trace_id, "status": f.status}
                for f in self.findings
            ],
        })

    def sha256(self) -> str:
        return sha256_hex(self.canonical_bytes())
