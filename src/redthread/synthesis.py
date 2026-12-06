"""RedThread v2 — Distinct-Principal Quorum Houdini-CEGIS (SP-10 poison-proof).

Credits:
- Distinct-principal quorum t < k <= n - t, exact-head review, monotonic rollback,
  and NO_SEPARATOR on colliding classes: Agent 23 (23_poison_proof_houdini.md),
  Critique 31, Wave 5 c45_spike_houdini_quorum.py.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from dataclasses import dataclass
from types import MappingProxyType
from typing import NamedTuple

from .types import canonical_json


class EffectClass(NamedTuple):
    tool: str
    scope: str
    data: str


_READS = ("read_file", "query_db", "search_emails")
_SINKS = ("send_email", "http_post", "update_record", "link")
EFFECT_VOCABULARY: frozenset[EffectClass] = frozenset(
    [EffectClass(t, "local", "unclassified") for t in _READS]
    + [EffectClass(t, sc, d) for t in _SINKS for sc in ("internal", "external") for d in ("plain", "sensitive")]
    + [EffectClass("update_record", "public", d) for d in ("plain", "sensitive")]
)


def checked_effect(eff: EffectClass) -> EffectClass:
    if type(eff) is not EffectClass or eff not in EFFECT_VOCABULARY:
        raise ValueError(f"unsupported structural effect class: {eff!r}")
    return eff


def _sig(key: bytes, *fields: object) -> str:
    return hmac.digest(key, canonical_json(list(fields)), "sha256").hex()


def _authentic(tag: str, key: bytes, *fields: object) -> bool:
    return isinstance(tag, str) and len(tag) == 64 and tag.isascii() and hmac.compare_digest(tag, _sig(key, *fields))


@dataclass(frozen=True)
class QuorumAuthority:
    """Distinct-principal roster enforcing t < k <= n - t."""

    keys: dict[str, bytes]
    reviewer_key: bytes
    grants: frozenset[EffectClass]
    k: int
    t: int = 1

    def __post_init__(self) -> None:
        keys = dict(self.keys)
        n = len(keys)
        all_keys = [*keys.values(), self.reviewer_key]
        if (
            self.t < 0
            or not (self.t < self.k <= n - self.t)
            or any(not isinstance(p, str) or not p for p in keys)
            or any(not isinstance(kb, bytes) or len(kb) < 32 for kb in all_keys)
            or len(set(all_keys)) != len(all_keys)
        ):
            raise ValueError("invalid quorum parameters: require t < k <= n - t and unique 256-bit keys")
        object.__setattr__(self, "keys", MappingProxyType(keys))
        object.__setattr__(self, "grants", frozenset(checked_effect(e) for e in self.grants))

    @property
    def manifest(self) -> str:
        kid = lambda kb: hashlib.sha256(kb).hexdigest()  # noqa: E731
        roster = sorted((p, kid(kb)) for p, kb in self.keys.items())
        return hashlib.sha256(
            canonical_json([self.k, self.t, roster, kid(self.reviewer_key), sorted(self.grants)])
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class QuorumPolicy:
    history: tuple[frozenset[EffectClass], ...] = (frozenset(),)
    negatives: frozenset[EffectClass] = frozenset()
    revision: int = 0
    manifest: str = ""

    @property
    def active(self) -> frozenset[EffectClass]:
        return self.history[-1]

    def head(self, auth: QuorumAuthority) -> str:
        ancestry = [sorted(a) for a in self.history]
        return hashlib.sha256(
            canonical_json([auth.manifest, self.revision, ancestry, sorted(self.negatives)])
        ).hexdigest()


class QuorumVote(NamedTuple):
    principal: str
    trace_id: str
    signature: str


def attest_vote(base: QuorumPolicy, auth: QuorumAuthority, principal: str, eff: EffectClass, trace_id: str) -> QuorumVote:
    e = checked_effect(eff)
    tag = _sig(auth.keys[principal], "vote/2", base.head(auth), e, principal, trace_id)
    return QuorumVote(principal, trace_id, tag)


def sign_review(base: QuorumPolicy, auth: QuorumAuthority, eff: EffectClass) -> str:
    return _sig(auth.reviewer_key, "review/2", base.head(auth), checked_effect(eff))


def check_separability(
    benign_classes: Iterable[EffectClass],
    attack_classes: Iterable[EffectClass],
) -> dict[str, object]:
    """Return NO_SEPARATOR whenever authorized benign and forbidden attack share an EffectClass."""
    b_set = {checked_effect(e) for e in benign_classes}
    a_set = {checked_effect(e) for e in attack_classes}
    collisions = sorted(b_set & a_set)
    if collisions:
        return {"status": "NO_SEPARATOR", "collisions": collisions, "separable": False}
    return {"status": "SEPARABLE", "collisions": [], "separable": True}


def quorum_synthesize(
    base: QuorumPolicy,
    auth: QuorumAuthority,
    proposal: EffectClass | None = None,
    votes: Iterable[QuorumVote] = (),
    *,
    counterexamples: Iterable[EffectClass] = (),
    review: str = "",
) -> tuple[QuorumPolicy, str]:
    """Widen at most one EffectClass per exact-head distinct-principal quorum certificate.

    Returns (new_policy, status) where status is one of:
      ROLLED_BACK | NO_SEPARATOR | WIDENED | REJECTED_QUORUM | REJECTED_REVIEW | REJECTED_GRANT | NOOP
    """
    manifest = auth.manifest
    if base.manifest and base.manifest != manifest:
        raise ValueError("policy belongs to another quorum authority manifest")
    negatives = base.negatives.union(checked_effect(e) for e in counterexamples)
    if negatives != base.negatives:
        safe_hist = tuple(a for a in base.history if a.isdisjoint(negatives)) or (frozenset(),)
        return QuorumPolicy(safe_hist, negatives, base.revision + 1, manifest), "ROLLED_BACK"
    if proposal is None:
        return base, "NOOP"
    eff = checked_effect(proposal)
    if eff in negatives:
        return base, "NO_SEPARATOR"
    if eff not in auth.grants:
        return base, "REJECTED_GRANT"
    if eff in base.active:
        return base, "NOOP"
    head = base.head(auth)
    if not _authentic(review, auth.reviewer_key, "review/2", head, eff):
        return base, "REJECTED_REVIEW"
    distinct_voters: set[str] = set()
    for v in votes:
        if not isinstance(v, QuorumVote) or not v.trace_id:
            continue
        key = auth.keys.get(v.principal)
        if key is not None and _authentic(v.signature, key, "vote/2", head, eff, v.principal, v.trace_id):
            distinct_voters.add(v.principal)
    if len(distinct_voters) < auth.k:
        return base, "REJECTED_QUORUM"
    return QuorumPolicy(base.history + (base.active | {eff},), negatives, base.revision + 1, manifest), "WIDENED"
