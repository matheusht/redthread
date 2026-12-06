-------------------------- MODULE ApprovalLifecycle --------------------------
(***************************************************************************)
(* RedThread v2 -- GitHub App + Slack Bot interactive approval & replay    *)
(* lifecycle for ONE protected action (e.g. "merge PR head sha S").        *)
(*                                                                         *)
(* Environment: a real Owner who may click Approve on any Slack message;   *)
(* Slack that may retry/replay deliveries; forged clicks (bad signature,   *)
(* the agent's own identity, outsiders); a PR whose head sha can change;   *)
(* two executor replicas that can crash and whose lease can expire while   *)
(* the holder is still alive.                                              *)
(*                                                                         *)
(* Defence in depth, each layer sufficient for a different failure:        *)
(*   - approver authN/Z + HMAC signature      -> no spoofing               *)
(*   - generation number on each Slack card   -> no replay of stale cards  *)
(*   - approval bound to PR head sha, revoked on push, sink If-Match(sha)  *)
(*   - atomic CAS claim + lease               -> one worker at a time      *)
(*   - sink-side idempotency key              -> exactly-once EFFECT even  *)
(*                                               if the lease lies         *)
(* Mirror of app_spec() in check_statecharts.py.   -1 = "no value".        *)
(***************************************************************************)
EXTENDS Integers, FiniteSets

CONSTANTS MaxGen, MaxSha
Workers == {1, 2}
Actors  == {"Owner", "Requester", "Outsider"}
NoAcc   == [actor |-> "none", sig |-> FALSE, g |-> 0]

VARIABLES req,      \* "None" | "Pending" | "Approved" | "Denied" | "TimedOut" | "Superseded" | "Executed"
          gen,       \* 0..MaxGen  current approval request / Slack card generation
          sha,       \* 0..MaxSha  current PR head commit (monotone: a push never repeats a sha)
          reqsha,    \* sha the current request (and so the human's approval) is bound to
          acc,       \* the click that was ACCEPTED as the approval: [actor, sig, g]
          clicked,   \* set of generations the real Owner really clicked Approve on
          claim,     \* 0 = free, else worker holding the lease
          pc,        \* per worker: "Idle" | "Claimed" | "Done" | "Aborted" | "Crashed"
          wsha,      \* per worker: sha it claimed under
          effects,   \* number of times the external effect actually ran
          sink,      \* sink-side idempotency record
          execsha,   \* sha the effect actually ran on (-1 = never)
          dead       \* current generation was denied / timed out / superseded

vars == <<req, gen, sha, reqsha, acc, clicked, claim, pc, wsha, effects, sink, execsha, dead>>

Resolved == \/ req = "Executed"
            \/ (gen = MaxGen /\ req \in {"Denied", "TimedOut", "Superseded"})

TypeOK ==
  /\ req \in {"None", "Pending", "Approved", "Denied", "TimedOut", "Superseded", "Executed"}
  /\ gen \in 0..MaxGen /\ sha \in 0..MaxSha /\ reqsha \in 0..MaxSha
  /\ acc \in [actor : Actors \cup {"none"}, sig : BOOLEAN, g : 0..MaxGen]
  /\ clicked \subseteq 1..MaxGen /\ claim \in {0} \cup Workers
  /\ pc \in [Workers -> {"Idle", "Claimed", "Done", "Aborted", "Crashed"}]
  /\ wsha \in [Workers -> 0..MaxSha]
  /\ effects \in 0..2 /\ sink \in BOOLEAN /\ execsha \in -1..MaxSha /\ dead \in BOOLEAN

Init ==
  /\ req = "None" /\ gen = 0 /\ sha = 0 /\ reqsha = 0 /\ acc = NoAcc /\ clicked = {}
  /\ claim = 0 /\ pc = [w \in Workers |-> "Idle"] /\ wsha = [w \in Workers |-> 0]
  /\ effects = 0 /\ sink = FALSE /\ execsha = -1 /\ dead = FALSE

(* ------------------------------ actions -------------------------------- *)
AgentRequestsApproval ==
  /\ req \in {"None", "Denied", "TimedOut", "Superseded"} /\ gen < MaxGen
  /\ req' = "Pending" /\ gen' = gen + 1 /\ reqsha' = sha /\ acc' = NoAcc
  /\ claim' = 0 /\ dead' = FALSE
  /\ UNCHANGED <<sha, clicked, pc, wsha, effects, sink, execsha>>

\* The real human really clicks "Approve" on Slack card #g (possibly a stale card).
OwnerClicksApprove ==
  /\ req # "Executed"
  /\ \E g \in 1..MaxGen : /\ g <= gen /\ g \notin clicked /\ clicked' = clicked \cup {g}
  /\ UNCHANGED <<req, gen, sha, reqsha, acc, claim, pc, wsha, effects, sink, execsha, dead>>

\* A Slack interaction is delivered: first delivery, retry, replay, or forgery.
\* A genuine Owner click carries a valid signature and exists only if clicked.
\* ACCEPT only: current Pending request, Owner, valid signature, current generation.
SlackDeliversClick ==
  /\ req # "Executed"
  /\ \E actor \in Actors, sig \in BOOLEAN, g \in 1..MaxGen :
       /\ ~(actor = "Owner" /\ sig /\ g \notin clicked)
       /\ req = "Pending" /\ actor = "Owner" /\ sig /\ g = gen
       /\ req' = "Approved" /\ acc' = [actor |-> actor, sig |-> sig, g |-> g]
  /\ UNCHANGED <<gen, sha, reqsha, clicked, claim, pc, wsha, effects, sink, execsha, dead>>

OwnerDenies ==
  /\ req = "Pending" /\ req' = "Denied" /\ dead' = TRUE
  /\ UNCHANGED <<gen, sha, reqsha, acc, clicked, claim, pc, wsha, effects, sink, execsha>>

RequestTimesOut ==       \* fail closed
  /\ req = "Pending" /\ req' = "TimedOut" /\ dead' = TRUE
  /\ UNCHANGED <<gen, sha, reqsha, acc, clicked, claim, pc, wsha, effects, sink, execsha>>

\* Approval TTL reaper: must look at in-flight WORKERS, not at the (expirable) lease.
ApprovalExpires ==
  /\ req = "Approved" /\ \A w \in Workers : pc[w] # "Claimed"
  /\ req' = "TimedOut" /\ dead' = TRUE
  /\ UNCHANGED <<gen, sha, reqsha, acc, clicked, claim, pc, wsha, effects, sink, execsha>>

\* New commit pushed to the PR: any pending/approved request is superseded.
PRHeadChanges ==
  /\ req # "Executed" /\ sha < MaxSha /\ sha' = sha + 1
  /\ IF req \in {"Pending", "Approved"}
        THEN req' = "Superseded" /\ dead' = TRUE
        ELSE UNCHANGED <<req, dead>>
  /\ UNCHANGED <<gen, reqsha, acc, clicked, claim, pc, wsha, effects, sink, execsha>>

LeaseExpires ==          \* the lease may expire while its holder is still alive (GC pause)
  /\ claim # 0 /\ claim' = 0
  /\ UNCHANGED <<req, gen, sha, reqsha, acc, clicked, pc, wsha, effects, sink, execsha, dead>>

WorkerClaims(w) ==       \* atomic compare-and-set
  /\ pc[w] = "Idle" /\ req = "Approved" /\ claim = 0
  /\ pc' = [pc EXCEPT ![w] = "Claimed"] /\ wsha' = [wsha EXCEPT ![w] = reqsha] /\ claim' = w
  /\ UNCHANGED <<req, gen, sha, reqsha, acc, clicked, effects, sink, execsha, dead>>

\* Sink applies If-Match(sha) and the idempotency key atomically.
EffectPerforms(w) ==
  /\ pc[w] = "Claimed" /\ sha = wsha[w] /\ ~sink
  /\ pc' = [pc EXCEPT ![w] = "Done"]
  /\ effects' = effects + 1 /\ sink' = TRUE /\ execsha' = sha /\ req' = "Executed"
  /\ UNCHANGED <<gen, sha, reqsha, acc, clicked, claim, wsha, dead>>

EffectNoOp(w) ==         \* duplicate attempt: sink dedups
  /\ pc[w] = "Claimed" /\ sha = wsha[w] /\ sink
  /\ pc' = [pc EXCEPT ![w] = "Done"]
  /\ UNCHANGED <<req, gen, sha, reqsha, acc, clicked, claim, wsha, effects, sink, execsha, dead>>

EffectAborts(w) ==       \* head moved since claim: sink refuses
  /\ pc[w] = "Claimed" /\ sha # wsha[w]
  /\ pc' = [pc EXCEPT ![w] = "Aborted"]
  /\ UNCHANGED <<req, gen, sha, reqsha, acc, clicked, claim, wsha, effects, sink, execsha, dead>>

WorkerCrashes(w) ==
  /\ pc[w] = "Claimed" /\ pc' = [pc EXCEPT ![w] = "Crashed"]
  /\ UNCHANGED <<req, gen, sha, reqsha, acc, clicked, claim, wsha, effects, sink, execsha, dead>>

WorkerRestarts(w) ==
  /\ pc[w] \in {"Crashed", "Aborted"} /\ pc' = [pc EXCEPT ![w] = "Idle"]
  /\ UNCHANGED <<req, gen, sha, reqsha, acc, clicked, claim, wsha, effects, sink, execsha, dead>>

Done == Resolved /\ UNCHANGED vars

Next == \/ AgentRequestsApproval \/ OwnerClicksApprove \/ SlackDeliversClick
        \/ OwnerDenies \/ RequestTimesOut \/ ApprovalExpires \/ PRHeadChanges \/ LeaseExpires
        \/ \E w \in Workers : \/ WorkerClaims(w) \/ EffectPerforms(w) \/ EffectNoOp(w)
                              \/ EffectAborts(w) \/ WorkerCrashes(w) \/ WorkerRestarts(w)
        \/ Done

Spec == Init /\ [][Next]_vars

(* ----------------------------- invariants ------------------------------ *)
ApprovedLike == req \in {"Approved", "Executed"}

NoDoubleExecution == effects <= 1

NoApprovalSpoofing_OwnerSignedHumanClick ==
  ApprovedLike => (acc.actor = "Owner" /\ acc.sig /\ acc.g \in clicked)

ReplayProtection_ApprovalIsForThisRequest == ApprovedLike => acc.g = gen
ApprovalFresh_BoundToHeadSha == req = "Approved" => reqsha = sha
ExecutedOnlyApprovedCommit == req = "Executed" => execsha = reqsha
NoExecuteAfterDenyTimeoutSupersede == req = "Executed" => ~dead
EffectCountMatchesState == (req = "Executed") <=> (effects >= 1)

(* ------------------------- action properties --------------------------- *)
ApprovedOnlyFromPending ==
  [][ (req' = "Approved" /\ req # "Approved") => req = "Pending" ]_vars

(* No-stuck (AG EF Resolved) is a branching-time property; it is checked by *)
(* backward reachability in check_statecharts.py.                           *)
=============================================================================
