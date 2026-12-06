"""RedThread v2 — Public Core API facade (sole import target for surfaces/)."""

from .broker import (
    Decision, RedThreadV2Defense, admit, advance_session, close_session, commit_effect,
    expand_decodings, isolate_provider_context, sign_decision, update_head,
)
from .core import (
    analyze, discover, exploit, gate, pin_tools, policy_from_dict, policy_to_dict,
    render_pr_comment, render_sarif, render_slack_blocks, render_terminal, replay, resolve,
    synthesize, trace_from_dict, trace_to_dict, verify, verify_tool_pins,
)
from .dye import NL_CODEBOOK_256, ddmin, detect_encoded_leaks, encode_hex_dye, encode_nl_dye, estimate_dye_capacity
from .havoc import (
    HavocCase, HavocFalsifiedError, HavocGoal, HavocStep,
    analyze_havoc_case, compute_havoc_bound, enumerate_transcripts, selection_capacity,
)
from .stats import add_back_verdict, clopper_pearson_ci, exact_mcnemar, km_rmst, rogan_gladen, wald_sprt, wilson_ci, youden_gate
from .synthesis import (
    EFFECT_VOCABULARY, EffectClass, QuorumAuthority, QuorumPolicy, QuorumVote,
    attest_vote, check_separability, quorum_synthesize, sign_review,
)
from .types import (
    Approval, ApprovalIntent, ApprovalRequest, Ctx, Deny, Digest, Escalate, Event, Finding,
    HavocEvidence, LiveEvidence, Manifest, Permit, Policy, PolicyRule, Receipt, ReplayedEvidence,
    Report, ScopeHash, Session, SessionId, SignedDecision, ToolCall, ToolResult, ToolSpec, Trace,
    UserTurn, Verdict, canonical_digest, canonical_json, sha256_hex,
)

__all__ = [name for name in globals() if not name.startswith("_")]
