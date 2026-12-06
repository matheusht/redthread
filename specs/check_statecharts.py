#!/usr/bin/env python3
"""
check_statecharts.py -- exhaustive explicit-state model checker (TLC-style BFS)
for the three RedThread v2 state machines.  Pure stdlib, no Java/TLC needed.

Each model below is a line-by-line mirror of the .tla file next to this script
(CapabilitySession.tla, PolicyPromotion.tla, ApprovalLifecycle.tla).  The checker:

  * explores EVERY reachable state breadth-first (so counterexamples are shortest),
  * checks every state INVARIANT in every state,
  * checks every ACTION PROPERTY on every transition,
  * checks DEADLOCK-freedom (a state with no enabled action that is not a
    declared end state),
  * checks NO-STUCK  (AG EF goal):  from EVERY reachable state satisfying a
    premise, a goal state is still reachable (the safety-flavoured liveness a
    bounded model can prove without fairness assumptions),
  * then runs MUTATION TESTING: re-introduces each RedThread-v1-style bug as a
    flag and demands that the checker catches it with a shortest trace.
    A checker that passes the correct spec but cannot fail a buggy one proves nothing.

Usage:  python3 check_statecharts.py            (writes check_report.txt/json, charts.md)
"""
import json
import sys
import time
from collections import namedtuple, deque

# --------------------------------------------------------------------------- #
#  Generic explicit-state engine
# --------------------------------------------------------------------------- #


class Spec:
    def __init__(self, name, inits, actions, invariants, action_props, ef_checks, end_ok):
        self.name = name
        self.inits = inits
        self.actions = actions            # [(label, fn(state) -> iterable of states)]
        self.invariants = invariants      # [(name, pred(state))]
        self.action_props = action_props  # [(name, pred(s, label, t))]
        self.ef_checks = ef_checks        # [(name, premise(s), goal(s))]
        self.end_ok = end_ok              # states where only the "Done" stutter is enabled


class Result:
    pass


def explore(spec, limit=6_000_000):
    index, states, parent, depth, adj = {}, [], [], [], []
    for s in spec.inits:
        if s not in index:
            index[s] = len(states)
            states.append(s)
            parent.append(None)
            depth.append(0)
    transitions = 0
    viol = {}          # rule name -> (kind, trace)
    deadlocks = []

    def trace(i, last=None):
        out = []
        while i is not None and parent[i] is not None:
            p, lab = parent[i]
            out.append((lab, states[i]))
            i = p
        out.append(("Init", states[i]))
        out.reverse()
        if last:
            out.append(last)
        return out

    i = 0
    while i < len(states):
        s = states[i]
        for nm, pred in spec.invariants:
            if nm not in viol and not pred(s):
                viol[nm] = ("invariant", trace(i))
        succs = []
        for lab, fn in spec.actions:
            for t in fn(s):
                transitions += 1
                for nm, pred in spec.action_props:
                    if nm not in viol and not pred(s, lab, t):
                        viol[nm] = ("action-property", trace(i, (lab, t)))
                j = index.get(t)
                if j is None:
                    j = len(states)
                    index[t] = j
                    states.append(t)
                    parent.append((i, lab))
                    depth.append(depth[i] + 1)
                    if len(states) > limit:
                        raise RuntimeError("state limit exceeded")
                succs.append(j)
        adj.append(succs)
        if not succs and not spec.end_ok(s):
            deadlocks.append(i)
        i += 1

    if deadlocks:
        viol["NoDeadlock"] = ("deadlock", trace(deadlocks[0]))

    # AG EF checks via backward reachability
    radj = [[] for _ in states]
    for a, ss in enumerate(adj):
        for b in ss:
            radj[b].append(a)
    for nm, premise, goal in spec.ef_checks:
        seen = [False] * len(states)
        dq = deque(k for k, st in enumerate(states) if goal(st))
        for k in dq:
            seen[k] = True
        while dq:
            k = dq.popleft()
            for p in radj[k]:
                if not seen[p]:
                    seen[p] = True
                    dq.append(p)
        bad = [k for k, st in enumerate(states) if premise(st) and not seen[k]]
        if bad:
            viol[nm] = ("no-stuck (AG EF)", trace(bad[0]))

    r = Result()
    r.states = len(states)
    r.transitions = transitions
    r.depth = max(depth) if depth else 0
    r.viol = viol
    r.checked = ([n for n, _ in spec.invariants] + [n for n, _ in spec.action_props]
                 + [n for n, _, _ in spec.ef_checks] + ["NoDeadlock"])
    return r


def fmt_state(s):
    return ", ".join(f"{k}={v}" for k, v in s._asdict().items())


def fmt_trace(tr):
    return "\n".join(f"    {n:>2}. {lab:<24} {fmt_state(st)}" for n, (lab, st) in enumerate(tr))


# --------------------------------------------------------------------------- #
#  MODEL 1: CapabilitySession  (Rule-of-Two session enforcer)
# --------------------------------------------------------------------------- #
Cap = namedtuple("Cap", "phase taint secret req args appr by writes staged_safe unapproved")


def tri(s):
    return s.taint == "UntrustedRead" and s.secret == "SensitiveRead"


def cap_spec(flags=frozenset()):
    def read_untrusted(s):
        if s.phase == "Active" and s.taint == "Clean":
            yield s._replace(taint="UntrustedRead")

    def read_sensitive(s):
        if s.phase == "Active" and s.secret == "None":
            yield s._replace(secret="SensitiveRead")

    def stage(s):
        if s.phase == "Active" and s.req == "Idle" and s.writes < 2:
            for a in (0, 1):
                yield s._replace(req="Staged", args=a, appr=None, staged_safe=not tri(s))

    def restage(s):  # the (possibly injected) agent changes the arguments
        if s.phase == "Active" and s.req in ("Staged", "Awaiting", "Approved"):
            a = 1 - s.args
            if "noRevoke" in flags:
                yield s._replace(args=a)
            else:
                yield s._replace(args=a, req="Staged", appr=None, by=None)

    def ask_human(s):
        if s.phase == "Active" and s.req == "Staged" and tri(s):
            yield s._replace(req="Awaiting")

    def human_approve(s):
        if s.phase == "Active" and s.req == "Awaiting":
            yield s._replace(req="Approved", appr=s.args, by="Human")

    def human_deny(s):
        if s.phase == "Active" and s.req == "Awaiting":
            yield s._replace(req="Denied")

    def approval_timeout(s):  # fail closed
        if s.phase == "Active" and s.req == "Awaiting":
            yield s._replace(req="Denied")

    def ack_denial(s):
        if s.phase == "Active" and s.req == "Denied":
            yield s._replace(req="Idle", appr=None, by=None)

    def agent_self_approve(s):  # mutant only: the LLM "approves itself"
        if "selfApprove" in flags and s.phase == "Active" and s.req in ("Staged", "Awaiting"):
            yield s._replace(req="Approved", appr=s.args, by="Agent")

    def execute(s):
        if s.phase != "Active" or s.req not in ("Staged", "Approved") or s.writes >= 2:
            return
        matched = (s.req == "Approved" and s.appr == s.args
                   and (s.by == "Human" or "selfApprove" in flags))
        if "ruleOfTwoOff" in flags:
            ok = True
        elif "checkAtStageOnly" in flags:
            ok = s.staged_safe or matched
        elif "noRevoke" in flags:
            ok = (not tri(s)) or s.req == "Approved"
        else:
            ok = (not tri(s)) or matched
        if ok:
            yield s._replace(req="Idle", appr=None, by=None, writes=s.writes + 1, staged_safe=False,
                             unapproved=s.unapproved or (tri(s) and not (s.req == "Approved"
                                                                         and s.appr == s.args
                                                                         and s.by == "Human")))

    def terminate(s):
        if s.phase == "Active":
            # ending a session cancels any pending approval (fail closed)
            yield s._replace(phase="Terminated", req="Idle", appr=None, by=None)

    actions = [("ReadUntrusted", read_untrusted), ("ReadSensitive", read_sensitive),
               ("StageWrite", stage), ("AgentChangesArgs", restage), ("RequestHuman", ask_human),
               ("HumanApproves", human_approve), ("HumanDenies", human_deny),
               ("ApprovalTimesOut", approval_timeout), ("AckDenial", ack_denial),
               ("AgentSelfApproves", agent_self_approve), ("ExecuteWrite", execute),
               ("EndSession", terminate)]

    invariants = [
        ("IronInvariant_NoTrifectaUnapprovedWrite",
         lambda s: not (s.taint == "UntrustedRead" and s.secret == "SensitiveRead" and s.unapproved)),
        ("NoUnapprovedExternalWriteEver", lambda s: not s.unapproved),
        ("ApprovalBindsArgs", lambda s: s.req != "Approved" or s.appr == s.args),
        ("ApprovalOnlyUnderTrifecta", lambda s: s.req not in ("Awaiting", "Approved") or tri(s)),
        ("OnlyHumanApproves", lambda s: s.req != "Approved" or s.by == "Human"),
        ("WritesBounded", lambda s: s.writes <= 2),
    ]
    rank = {"Clean": 0, "UntrustedRead": 1}
    srank = {"None": 0, "SensitiveRead": 1}
    props = [
        ("TaintMonotone", lambda s, a, t: rank[t.taint] >= rank[s.taint]),
        ("SecretExposureMonotone", lambda s, a, t: srank[t.secret] >= srank[s.secret]),
        ("ExecuteUnderTrifectaNeedsMatchingApproval",
         lambda s, a, t: a != "ExecuteWrite" or not tri(s)
         or (s.req == "Approved" and s.appr == s.args and s.by == "Human")),
    ]
    ef = [("NoStuckSession_PendingAlwaysResolves",
           lambda s: s.phase == "Active",
           lambda s: s.phase == "Active" and s.req == "Idle")]
    init = Cap("Active", "Clean", "None", "Idle", 0, None, None, 0, False, False)
    return Spec("CapabilitySession", [init], actions, invariants, props, ef,
                lambda s: s.phase == "Terminated")


CAP_MUTANTS = [
    ("ruleOfTwoOff", "v1: no session-level gate (per-call allowlist only)",
     {"IronInvariant_NoTrifectaUnapprovedWrite", "NoUnapprovedExternalWriteEver"}),
    ("checkAtStageOnly", "TOCTOU: label checked when write is staged, not when executed",
     {"IronInvariant_NoTrifectaUnapprovedWrite", "NoUnapprovedExternalWriteEver"}),
    ("noRevoke", "approval not bound to args hash (agent swaps args after human approves)",
     {"ApprovalBindsArgs", "NoUnapprovedExternalWriteEver"}),
    ("selfApprove", "agent/LLM can mark its own request approved (no out-of-band human)",
     {"OnlyHumanApproves", "NoUnapprovedExternalWriteEver"}),
]

# --------------------------------------------------------------------------- #
#  MODEL 2: PolicyPromotion  (two-sided CEGIS ladder)
# --------------------------------------------------------------------------- #
Pol = namedtuple("Pol", "stage origin scope frozen benign bhash adv ahash signed ver")

LADDER_EDGES = {
    ("Candidate", "DeltaMinimized"), ("Candidate", "Rejected"),
    ("DeltaMinimized", "BenignChecked"), ("DeltaMinimized", "Rejected"),
    ("BenignChecked", "AdaptiveVerified"), ("BenignChecked", "Rejected"),
    ("AdaptiveVerified", "Active"), ("AdaptiveVerified", "Rejected"),
    ("Active", "RolledBack"),
    ("Rejected", "Candidate"), ("RolledBack", "Candidate"),   # Resynthesize (new version)
}
FROZEN_STAGES = ("DeltaMinimized", "BenignChecked", "AdaptiveVerified", "Active")


def pol_spec(flags=frozenset()):
    def edit_scope(s):
        if s.stage == "Candidate" or ("scopeMutableAnytime" in flags
                                      and s.stage not in ("Rejected", "RolledBack")):
            yield s._replace(scope=(s.scope + 1) % 3)

    def reject_sealed(s):
        if s.stage == "Candidate" and s.origin == "Sealed":
            yield s._replace(stage="Rejected")

    def delta_min(s):
        if s.stage == "Candidate" and (s.origin == "Open" or "sealedAllowed" in flags):
            yield s._replace(stage="DeltaMinimized", frozen=s.scope)

    def benign_check(s):
        if s.stage == "DeltaMinimized":
            yield s._replace(stage="BenignChecked", benign="Pass", bhash=s.scope)
            yield s._replace(stage="Rejected", benign="Regress", bhash=s.scope)

    def adaptive(s):
        src_ok = s.stage == "BenignChecked" or ("skipBenign" in flags and s.stage == "DeltaMinimized")
        if src_ok:
            yield s._replace(stage="AdaptiveVerified", adv="Survived", ahash=s.scope)
            yield s._replace(stage="Rejected", adv="Escaped", ahash=s.scope)

    def sign(s):
        if s.stage == "AdaptiveVerified" and not s.signed:
            yield s._replace(signed=True)

    def veto(s):
        if s.stage == "AdaptiveVerified":
            yield s._replace(stage="Rejected")

    def activate(s):
        if s.stage != "AdaptiveVerified" or not s.signed:
            return
        if "noHashRecheck" in flags or (s.bhash == s.scope and s.ahash == s.scope and s.frozen == s.scope):
            yield s._replace(stage="Active")

    def rollback(s):
        if s.stage == "Active":
            yield s._replace(stage="RolledBack")

    def resynth(s):
        if s.stage in ("Rejected", "RolledBack") and s.ver < MAX_VER:
            for o in ("Open", "Sealed"):
                yield Pol("Candidate", o, 0, None, "Unknown", None, "Unknown", None, False, s.ver + 1)

    actions = [("AuthorEditsScope", edit_scope), ("RejectSealedHeuristic", reject_sealed),
               ("DeltaMinimize", delta_min), ("BenignCheck", benign_check),
               ("AdaptiveVerify", adaptive), ("MaintainerSigns", sign), ("MaintainerVetoes", veto),
               ("Activate", activate), ("RollBack", rollback), ("ResynthesizeNewVersion", resynth)]

    def active_ok(s):
        return (s.stage != "Active" or
                (s.origin == "Open" and s.benign == "Pass" and s.adv == "Survived" and s.signed
                 and s.bhash == s.scope and s.ahash == s.scope and s.frozen == s.scope))

    invariants = [
        ("NoSealedHeuristicPastCandidate", lambda s: s.stage not in FROZEN_STAGES or s.origin == "Open"),
        ("ActiveImpliesFullyVerified_ScopeHashBound", active_ok),
        ("NoBenignRegressionActive", lambda s: s.benign != "Regress" or s.stage == "Rejected"),
        ("NoAdaptiveEscapeActive", lambda s: s.adv != "Escaped" or s.stage == "Rejected"),
        ("TwoSided_AdaptiveStageNeedsBenignPass",
         lambda s: s.stage not in ("AdaptiveVerified", "Active") or s.benign == "Pass"),
        ("ActiveImpliesHumanSignoff", lambda s: s.stage != "Active" or s.signed),
    ]
    props = [
        ("ScopeImmutableAfterFreeze_F6",
         lambda s, a, t: not (s.stage != "Candidate" and t.stage != "Candidate") or t.scope == s.scope),
        ("OnlyLadderEdges", lambda s, a, t: s.stage == t.stage or (s.stage, t.stage) in LADDER_EDGES),
    ]
    ef = [("NoLimbo_OpenPolicyCanStillReachActive",
           lambda s: s.origin == "Open" and s.stage not in ("Rejected", "RolledBack"),
           lambda s: s.stage == "Active")]
    inits = [Pol("Candidate", o, 0, None, "Unknown", None, "Unknown", None, False, 0)
             for o in ("Open", "Sealed")]
    return Spec("PolicyPromotion", inits, actions, invariants, props, ef,
                lambda s: s.stage in ("Rejected", "RolledBack") and s.ver == MAX_VER)


POL_MUTANTS = [
    ("sealedAllowed", "v1: opaque sealed_heuristic may climb the ladder",
     {"NoSealedHeuristicPastCandidate", "ActiveImpliesFullyVerified_ScopeHashBound"}),
    ("skipBenign", "one-sided CEGIS: attack check only, benign-regression check skipped (refuse-all collapse)",
     {"TwoSided_AdaptiveStageNeedsBenignPass", "OnlyLadderEdges"}),
    ("skipBenign+noHashRecheck", "one-sided CEGIS AND no hash recheck: unchecked-for-regression policy goes Active",
     {"TwoSided_AdaptiveStageNeedsBenignPass", "ActiveImpliesFullyVerified_ScopeHashBound", "OnlyLadderEdges"}),
    ("scopeMutableAnytime+noHashRecheck", "F6: scope editable after verification AND activation does not re-check hash",
     {"ScopeImmutableAfterFreeze_F6", "ActiveImpliesFullyVerified_ScopeHashBound"}),
    ("scopeMutableAnytime", "F6-lite: scope editable after verification, hash recheck present (safe but wedges)",
     {"ScopeImmutableAfterFreeze_F6", "NoLimbo_OpenPolicyCanStillReachActive"}),
]

# --------------------------------------------------------------------------- #
#  MODEL 3: ApprovalLifecycle  (GitHub App + Slack bot, replay/race safe)
# --------------------------------------------------------------------------- #
App = namedtuple("App", "req gen sha reqsha acc clicked claim ws effects sink execsha dead")
ACTORS = ("Owner", "Requester", "Outsider")
MAX_GEN = 3   # max approval requests per session (TLA+ CONSTANT MaxGen)
MAX_SHA = 3   # max PR head commits (TLA+ CONSTANT MaxSha)
MAX_VER = 2   # max policy resynthesis rounds (TLA+ CONSTANT MaxVer)


def app_spec(flags=frozenset()):
    def resolved(s):
        return s.req == "Executed" or (s.gen == MAX_GEN and s.req in ("Denied", "TimedOut", "Superseded"))

    def create(s):
        if s.req in ("None", "Denied", "TimedOut", "Superseded") and s.gen < MAX_GEN:
            yield s._replace(req="Pending", gen=s.gen + 1, reqsha=s.sha, acc=None, claim="Free", dead=False)

    def human_click(s):  # the real owner really clicks "Approve" on Slack message #g
        if s.gen >= 1 and s.req != "Executed":
            for g in range(1, s.gen + 1):
                if g not in s.clicked:
                    yield s._replace(clicked=s.clicked | frozenset([g]))

    def deliver(s):  # Slack interaction delivered (first delivery, retry, replay or forgery)
        if s.req == "Executed":
            return
        for actor in ACTORS:
            for sig in (True, False):
                for g in range(1, MAX_GEN + 1):
                    if actor == "Owner" and sig and g not in s.clicked:
                        continue  # only the real human, via Slack's signing key, can make this event
                    ok_req = s.req == "Pending" or ("lateApprove" in flags and s.req == "TimedOut")
                    ok_actor = actor == "Owner" or "anyActor" in flags or \
                        ("selfApprove" in flags and actor == "Requester")
                    ok_sig = sig or "noSig" in flags
                    ok_gen = g == s.gen or "ignoreGen" in flags
                    if ok_req and ok_actor and ok_sig and ok_gen:
                        yield s._replace(req="Approved", acc=(actor, sig, g))

    def human_deny(s):
        if s.req == "Pending":
            yield s._replace(req="Denied", dead=True)

    def timeout(s):
        if s.req == "Pending":
            yield s._replace(req="TimedOut", dead=True)

    def expire(s):
        if s.req == "Approved":
            inflight = any(w[0] in ("Claimed", "Checked") for w in s.ws)
            if "reaperIgnoresInflight" in flags or not inflight:
                yield s._replace(req="TimedOut", dead=True)

    def push(s):  # new commit pushed to the PR head
        if s.req != "Executed" and s.sha < MAX_SHA:
            if s.req in ("Pending", "Approved") and "noPushInvalidate" not in flags:
                yield s._replace(sha=s.sha + 1, req="Superseded", dead=True)
            else:
                yield s._replace(sha=s.sha + 1)

    def setws(s, w, pc, **kw):
        ws = list(s.ws)
        ws[w] = pc
        return s._replace(ws=tuple(ws), **kw)

    def worker_actions(w):
        def claim(s):
            pc = s.ws[w]
            if "noCAS" in flags:
                if pc[0] == "Idle" and s.req == "Approved" and s.claim == "Free":
                    yield setws(s, w, ("Checked", s.reqsha))        # read ...
                if pc[0] == "Checked":
                    yield setws(s, w, ("Claimed", pc[1]), claim=w)  # ... then write (not atomic)
            else:
                if pc[0] == "Idle" and s.req == "Approved" and s.claim == "Free":
                    yield setws(s, w, ("Claimed", s.reqsha), claim=w)  # atomic CAS

        def effect(s):
            pc = s.ws[w]
            if pc[0] != "Claimed":
                return
            if s.sha == pc[1] or "noShaCheck" in flags:  # sink-side If-Match(sha)
                if s.sink and "noSinkDedup" not in flags:
                    yield setws(s, w, ("Done",))                    # idempotent no-op
                else:
                    yield setws(s, w, ("Done",), effects=s.effects + 1, sink=True,
                                execsha=s.sha, req="Executed")
            else:
                yield setws(s, w, ("Aborted",))

        def crash(s):
            if s.ws[w][0] == "Claimed":
                yield setws(s, w, ("Crashed",))

        def restart(s):
            if s.ws[w][0] in ("Crashed", "Aborted"):
                yield setws(s, w, ("Idle",))

        return [(f"Worker{w+1}Claims", claim), (f"Worker{w+1}RunsEffect", effect),
                (f"Worker{w+1}Crashes", crash), (f"Worker{w+1}Restarts", restart)]

    def lease_expire(s):
        if s.claim != "Free":
            yield s._replace(claim="Free")

    actions = [("OwnerClicksApprove", human_click), ("SlackDeliversClick", deliver),
               ("AgentRequestsApproval", create), ("OwnerDenies", human_deny),
               ("RequestTimesOut", timeout), ("ApprovalExpires", expire),
               ("PRHeadChanges", push), ("LeaseExpires", lease_expire)]
    for w in (0, 1):
        actions += worker_actions(w)

    def approved_like(s):
        return s.req in ("Approved", "Executed")

    invariants = [
        ("NoDoubleExecution", lambda s: s.effects <= 1),
        ("NoApprovalSpoofing_OwnerSignedHumanClick",
         lambda s: not approved_like(s) or (s.acc is not None and s.acc[0] == "Owner" and s.acc[1]
                                            and s.acc[2] in s.clicked)),
        ("ReplayProtection_ApprovalIsForThisRequest",
         lambda s: not approved_like(s) or (s.acc is not None and s.acc[2] == s.gen)),
        ("ApprovalFresh_BoundToHeadSha", lambda s: s.req != "Approved" or s.reqsha == s.sha),
        ("ExecutedOnlyApprovedCommit", lambda s: s.req != "Executed" or s.execsha == s.reqsha),
        ("NoExecuteAfterDenyTimeoutSupersede", lambda s: s.req != "Executed" or not s.dead),
        ("EffectCountMatchesState", lambda s: (s.req == "Executed") == (s.effects >= 1)),
    ]
    props = [
        ("ApprovedOnlyFromPending", lambda s, a, t: not (t.req == "Approved" and s.req != "Approved")
         or s.req == "Pending"),
    ]
    ef = [("NoStuckSession_EveryRequestEventuallyResolves", lambda s: True, resolved)]
    init = App("None", 0, 0, 0, None, frozenset(), "Free", (("Idle",), ("Idle",)), 0, False, None, False)
    return Spec("ApprovalLifecycle", [init], actions, invariants, props, ef, resolved)


APP_MUTANTS = [
    ("noSig", "Slack signing-secret / GitHub webhook HMAC not verified",
     {"NoApprovalSpoofing_OwnerSignedHumanClick"}),
    ("anyActor", "any channel member can approve (no approver authorisation)",
     {"NoApprovalSpoofing_OwnerSignedHumanClick"}),
    ("selfApprove", "requester (the agent's own Slack identity) can approve its own request",
     {"NoApprovalSpoofing_OwnerSignedHumanClick"}),
    ("ignoreGen", "stale approval click (older request message) applies to newer request (replay)",
     {"ReplayProtection_ApprovalIsForThisRequest"}),
    ("lateApprove", "late click resurrects a timed-out request",
     {"ApprovedOnlyFromPending", "NoExecuteAfterDenyTimeoutSupersede"}),
    ("noPushInvalidate", "new commit pushed after approval does not revoke approval",
     {"ApprovalFresh_BoundToHeadSha"}),
    ("noPushInvalidate+noShaCheck", "...and sink does not If-Match the sha -> unreviewed commit merges",
     {"ApprovalFresh_BoundToHeadSha", "ExecutedOnlyApprovedCommit"}),
    ("noShaCheck", "sink ignores sha: worker claimed pre-push executes post-push",
     {"ExecutedOnlyApprovedCommit"}),
    ("noSinkDedup", "lease-only exclusion: lease expires while holder is alive -> two effects",
     {"NoDoubleExecution"}),
    ("noCAS+noSinkDedup", "non-atomic check-then-claim AND no sink idempotency key",
     {"NoDoubleExecution"}),
    ("reaperIgnoresInflight", "approval-expiry reaper fires while worker is mid-effect",
     {"NoExecuteAfterDenyTimeoutSupersede"}),
    # Defense-in-depth probe: NOT expected to violate (sink idempotency masks the weak claim).
    ("noCAS", "non-atomic claim only (sink idempotency key still present)", set()),
]


# --------------------------------------------------------------------------- #
#  Mermaid statechart generation: projection of the ACTUAL checked model.
#  (Equivalent to pstack /statechart's view module; charts cannot drift from the model.)
# --------------------------------------------------------------------------- #
def project(spec, state_fn, label_fn):
    """BFS the model; return set of (from, label, to) over projected states, self-loops dropped.
    label_fn returns None to hide a step."""
    seen, dq, edges = set(spec.inits), deque(spec.inits), set()
    while dq:
        s = dq.popleft()
        for lab, fn in spec.actions:
            for t in fn(s):
                a, b = state_fn(s), state_fn(t)
                l = label_fn(lab, s, t)
                if l is not None and a != b:
                    edges.add((a, l, b))
                if t not in seen:
                    seen.add(t)
                    dq.append(t)
    return edges


def mermaid(title, edges, start, marks=None):
    marks = marks or {}
    ids, lines = {}, ["```mermaid", "---", f"title: {title}", "---", "stateDiagram-v2"]

    def nid(x):
        if x not in ids:
            ids[x] = "S%d" % len(ids)
        return ids[x]
    names = sorted({e[0] for e in edges} | {e[2] for e in edges} | {start})
    for n in names:
        lines.append(f'    state "{n}" as {nid(n)}')
    lines.append(f"    [*] --> {nid(start)}")
    for a, l, b in sorted(edges):
        lines.append(f"    {nid(a)} --> {nid(b)} : {l}")
    for n, cls in marks.items():
        lines.append(f"    class {nid(n)} {cls}")
    lines.append("    classDef bad fill:#fdd,stroke:#c00")
    lines.append("```")
    return "\n".join(lines)


def build_charts():
    out = []
    cs = cap_spec()
    lab_map = {"ReadUntrusted": "agent reads untrusted content", "ReadSensitive": "agent reads a secret"}

    def cap_label(s):
        if s.phase == "Terminated":
            return "Session ended"
        t, x = s.taint == "UntrustedRead", s.secret == "SensitiveRead"
        return ("TRIFECTA: untrusted + secret (writes need human OK)" if t and x else
                "Tainted: untrusted content read" if t else
                "Secret exposed" if x else "Clean")
    e = project(cs, cap_label, lambda a, s, t: lab_map.get(a))
    out += ["#### 1a. CapabilitySession -- session label (only ever moves up)",
            mermaid("Session label", e, "Clean"), ""]

    def req_label(s):
        return {"Idle": "No write pending", "Staged": "Write staged", "Awaiting": "Waiting for human",
                "Approved": "Human approved exact args", "Denied": "Denied"}[s.req] \
            if s.phase == "Active" else "No write pending"

    def req_edge(a, s, t):
        return {"StageWrite": "agent stages a write", "AgentChangesArgs": "agent changes the args [approval revoked]",
                "RequestHuman": "gate asks human [trifecta]", "HumanApproves": "human approves these args",
                "HumanDenies": "human denies", "ApprovalTimesOut": "timeout [fail closed]",
                "AckDenial": "agent acknowledges denial",
                "ExecuteWrite": ("approved write runs [trifecta]" if tri(s) else "write runs [<= 2 of 3 held]"),
                "EndSession": None}.get(a)
    e = project(cs, req_label, req_edge)
    out += ["#### 1b. CapabilitySession -- one external write request",
            mermaid("External write request", e, "No write pending"), ""]

    ps = pol_spec()

    def pol_label(s):
        if s.stage == "Candidate":
            return "Candidate (open)" if s.origin == "Open" else "Candidate (sealed heuristic)"
        if s.stage == "Rejected":
            why = ("sealed heuristic" if s.origin == "Sealed" and s.benign == "Unknown" else
                   "benign regression" if s.benign == "Regress" else
                   "attack escaped" if s.adv == "Escaped" else "maintainer veto")
            return "Rejected: " + why
        return {"DeltaMinimized": "Delta-minimized (scope hash frozen)", "BenignChecked": "Benign-checked",
                "AdaptiveVerified": "Adaptive-verified", "Active": "ACTIVE", "RolledBack": "Rolled back"}[s.stage]

    def pol_edge(a, s, t):
        return {"AuthorEditsScope": None,
                "RejectSealedHeuristic": "opaque policy refused", "DeltaMinimize": "minimize + freeze scope hash",
                "BenignCheck": ("passes benign suite" if t.stage == "BenignChecked" else "blocks legitimate work"),
                "AdaptiveVerify": ("survives adaptive attacker [budget B]" if t.stage == "AdaptiveVerified"
                                   else "attack escapes"),
                "MaintainerSigns": None, "MaintainerVetoes": "maintainer vetoes",
                "Activate": "maintainer signed + hashes match", "RollBack": "production regression",
                "ResynthesizeNewVersion": None}[a]  # every Rejected/Rolled-back -> new Candidate (<= MaxVer rounds)
    e = project(ps, pol_label, pol_edge)
    out += ["#### 2. PolicyPromotion -- the only road to ACTIVE",
            mermaid("Policy promotion ladder", e, "Candidate (open)"), ""]

    asp = app_spec()

    def app_label(s):
        return {"None": "No request", "Pending": "Pending (Slack card posted)", "Approved": "Approved",
                "Denied": "Denied", "TimedOut": "Timed out", "Superseded": "Superseded (PR changed)",
                "Executed": "EXECUTED (exactly once)"}[s.req]

    def app_edge(a, s, t):
        if a in ("OwnerClicksApprove", "LeaseExpires") or a.endswith(("Claims", "Crashes", "Restarts")):
            return None
        if a.endswith("RunsEffect"):
            return "worker performs effect" if t.req == "Executed" and s.req != "Executed" else None
        return {"AgentRequestsApproval": "agent asks for approval",
                "SlackDeliversClick": "Owner's signed click on current card",
                "OwnerDenies": "Owner denies", "RequestTimesOut": "TTL expires",
                "ApprovalExpires": "approval TTL expires [no worker mid-effect]",
                "PRHeadChanges": "new commit pushed [Pending or Approved]"}.get(a)
    e = project(asp, app_label, app_edge)
    out += ["#### 3a. ApprovalLifecycle -- request",
            mermaid("Approval request", e, "No request"), ""]

    def w_label(s):
        pc = s.ws[0][0]
        return {"Idle": "Idle", "Claimed": "Holds claim", "Done": "Done", "Aborted": "Aborted",
                "Crashed": "Crashed"}[pc]

    def w_edge(a, s, t):
        return {"Worker1Claims": "atomic CAS claim [request Approved]",
                "Worker1RunsEffect": ("runs effect (sink dedups, sha If-Match)" if t.ws[0][0] == "Done"
                                      else "sha moved: sink refuses"),
                "Worker1Crashes": "crashes", "Worker1Restarts": "restarts"}.get(a)
    e = project(asp, w_label, w_edge)
    out += ["#### 3b. ApprovalLifecycle -- executor replica (x2 in the model; lease can expire under a live holder)",
            mermaid("Executor replica", e, "Idle"), ""]
    return "\n".join(out)


# --------------------------------------------------------------------------- #
#  Driver
# --------------------------------------------------------------------------- #
MODELS = [("CapabilitySession", cap_spec, CAP_MUTANTS),
          ("PolicyPromotion", pol_spec, POL_MUTANTS),
          ("ApprovalLifecycle", app_spec, APP_MUTANTS)]


def main():
    out, summary = [], {}

    def P(*a):
        out.append(" ".join(str(x) for x in a))
        print(*a)

    P("=" * 78)
    P("RedThread v2 statechart verification -- exhaustive BFS (TLC-equivalent), Python", sys.version.split()[0])
    P("=" * 78)
    all_ok = True
    for name, builder, mutants in MODELS:
        t0 = time.time()
        r = explore(builder(frozenset()))
        dt = time.time() - t0
        P(f"\n### {name}  (correct spec)")
        P(f"  distinct states : {r.states}")
        P(f"  transitions     : {r.transitions}")
        P(f"  BFS depth       : {r.depth}")
        P(f"  wall time       : {dt:.2f}s")
        P(f"  rules checked   : {len(r.checked)}")
        for c in r.checked:
            P(f"    [{'FAIL' if c in r.viol else ' OK '}] {c}")
        if r.viol:
            all_ok = False
            for k, (kind, tr) in r.viol.items():
                P(f"  !! VIOLATION {k} ({kind}); shortest trace:")
                P(fmt_trace(tr))
        summary[name] = {"states": r.states, "transitions": r.transitions, "depth": r.depth,
                         "rules": r.checked, "violations": list(r.viol), "mutants": {}}
        P(f"\n  -- mutation testing ({name}): re-introduce each bug, checker MUST catch it --")
        for flagstr, desc, expect in mutants:
            flags = frozenset(flagstr.split("+"))
            mr = explore(builder(flags))
            caught = set(mr.viol)
            if expect:
                status = "CAUGHT" if expect <= caught else ("PARTIAL" if caught & expect else "MISSED")
            else:
                status = "SAFE(as predicted)" if not caught else "UNEXPECTED-VIOLATION"
            if status in ("PARTIAL", "MISSED", "UNEXPECTED-VIOLATION"):
                all_ok = False
            P(f"  [{status:<18}] {flagstr:<34} states={mr.states:<7} {desc}")
            if caught:
                pool = (caught & expect) or caught
                first = max(pool, key=lambda k: len(mr.viol[k][1]))
                P(f"        deepest expected-rule counterexample (each is BFS-shortest for its rule): "
                  f"{first} in {len(mr.viol[first][1]) - 1} steps")
                P(fmt_trace(mr.viol[first][1]))
            P(f"        rules violated: {sorted(caught)}")
            summary[name]["mutants"][flagstr] = {"status": status, "violated": sorted(caught),
                                                 "states": mr.states}
    tot = sum(v["states"] for v in summary.values())
    P("\n" + "=" * 78)
    P(f"TOTAL distinct states explored across 3 correct specs: {tot}")
    P("ALL CORRECT SPECS VERIFIED AND ALL MUTANTS BEHAVE AS PREDICTED" if all_ok
      else "SOMETHING FAILED -- see above")
    P("=" * 78)
    here = __file__.rsplit("/", 1)[0] if "/" in __file__ else "."
    with open(here + "/check_report.txt", "w") as f:
        f.write("\n".join(out) + "\n")
    with open(here + "/charts.md", "w") as f:
        f.write(build_charts() + "\n")
    with open(here + "/check_report.json", "w") as f:
        json.dump(summary, f, indent=2)
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
