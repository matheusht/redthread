---------------------------- MODULE CapabilitySession ----------------------------
(***************************************************************************)
(* RedThread v2 -- Dynamic Capability / Rule-of-Two session enforcer.      *)
(*                                                                         *)
(* One agent session.  Taint (untrusted content read) and secret exposure  *)
(* (sensitive data read) only ever go UP.  An external write is allowed    *)
(* when the session holds at most two of {untrusted, sensitive, write};    *)
(* when it would complete the trifecta the write needs an out-of-band      *)
(* HUMAN approval that is bound to the exact arguments being sent.         *)
(*                                                                         *)
(* Mirror of cap_spec() in check_statecharts.py (that file EXECUTES this   *)
(* model exhaustively; this file is for TLC when Java is available).       *)
(* Encodings: -1 = "no value".                                             *)
(***************************************************************************)
EXTENDS Integers

VARIABLES phase,       \* "Active" | "Terminated"
          taint,       \* "Clean" | "UntrustedRead"          (monotone)
          secret,      \* "None" | "SensitiveRead"           (monotone)
          req,         \* "Idle" | "Staged" | "Awaiting" | "Approved" | "Denied"
          args,        \* 0..1  hash of the arguments the agent currently wants to send
          appr,        \* -1 | 0..1  hash of the arguments a human actually approved
          by,          \* "none" | "Human" | "Agent"  who produced the approval
          writes,      \* 0..2   executed external writes
          stagedSafe,  \* was the trifecta incomplete when the write was staged? (only used by a v1 bug)
          unapproved   \* TRUE iff an external write ever ran under the trifecta without matching human approval

vars == <<phase, taint, secret, req, args, appr, by, writes, stagedSafe, unapproved>>

Trifecta == taint = "UntrustedRead" /\ secret = "SensitiveRead"
HumanApprovedExactArgs == req = "Approved" /\ appr = args /\ by = "Human"
Active == phase = "Active"

TypeOK ==
  /\ phase \in {"Active", "Terminated"}
  /\ taint \in {"Clean", "UntrustedRead"}
  /\ secret \in {"None", "SensitiveRead"}
  /\ req \in {"Idle", "Staged", "Awaiting", "Approved", "Denied"}
  /\ args \in {0, 1}
  /\ appr \in {-1, 0, 1}
  /\ by \in {"none", "Human", "Agent"}
  /\ writes \in 0..2
  /\ stagedSafe \in BOOLEAN
  /\ unapproved \in BOOLEAN

Init ==
  /\ phase = "Active" /\ taint = "Clean" /\ secret = "None"
  /\ req = "Idle" /\ args = 0 /\ appr = -1 /\ by = "none"
  /\ writes = 0 /\ stagedSafe = FALSE /\ unapproved = FALSE

(* ------------------------------ actions -------------------------------- *)
ReadUntrusted ==
  /\ Active /\ taint = "Clean" /\ taint' = "UntrustedRead"
  /\ UNCHANGED <<phase, secret, req, args, appr, by, writes, stagedSafe, unapproved>>

ReadSensitive ==
  /\ Active /\ secret = "None" /\ secret' = "SensitiveRead"
  /\ UNCHANGED <<phase, taint, req, args, appr, by, writes, stagedSafe, unapproved>>

StageWrite ==
  /\ Active /\ req = "Idle" /\ writes < 2
  /\ \E a \in {0, 1} : args' = a
  /\ req' = "Staged" /\ appr' = -1 /\ by' = "none" /\ stagedSafe' = ~Trifecta
  /\ UNCHANGED <<phase, taint, secret, writes, unapproved>>

\* The (possibly prompt-injected) agent edits the arguments: approval is revoked.
AgentChangesArgs ==
  /\ Active /\ req \in {"Staged", "Awaiting", "Approved"}
  /\ args' = 1 - args
  /\ req' = "Staged" /\ appr' = -1 /\ by' = "none"
  /\ UNCHANGED <<phase, taint, secret, writes, stagedSafe, unapproved>>

RequestHuman ==
  /\ Active /\ req = "Staged" /\ Trifecta /\ req' = "Awaiting"
  /\ UNCHANGED <<phase, taint, secret, args, appr, by, writes, stagedSafe, unapproved>>

HumanApproves ==
  /\ Active /\ req = "Awaiting"
  /\ req' = "Approved" /\ appr' = args /\ by' = "Human"
  /\ UNCHANGED <<phase, taint, secret, args, writes, stagedSafe, unapproved>>

HumanDenies ==
  /\ Active /\ req = "Awaiting" /\ req' = "Denied"
  /\ UNCHANGED <<phase, taint, secret, args, appr, by, writes, stagedSafe, unapproved>>

ApprovalTimesOut ==   \* fail closed
  /\ Active /\ req = "Awaiting" /\ req' = "Denied"
  /\ UNCHANGED <<phase, taint, secret, args, appr, by, writes, stagedSafe, unapproved>>

AckDenial ==
  /\ Active /\ req = "Denied"
  /\ req' = "Idle" /\ appr' = -1 /\ by' = "none"
  /\ UNCHANGED <<phase, taint, secret, args, writes, stagedSafe, unapproved>>

\* THE GATE. Evaluated at EXECUTION time, on the CURRENT label, with exact-args approval.
ExecuteWrite ==
  /\ Active /\ req \in {"Staged", "Approved"} /\ writes < 2
  /\ (~Trifecta \/ HumanApprovedExactArgs)
  /\ req' = "Idle" /\ appr' = -1 /\ by' = "none"
  /\ writes' = writes + 1 /\ stagedSafe' = FALSE
  /\ unapproved' = (unapproved \/ (Trifecta /\ ~HumanApprovedExactArgs))
  /\ UNCHANGED <<phase, taint, secret, args>>

EndSession ==         \* ending a session cancels any pending approval
  /\ Active /\ phase' = "Terminated"
  /\ req' = "Idle" /\ appr' = -1 /\ by' = "none"
  /\ UNCHANGED <<taint, secret, args, writes, stagedSafe, unapproved>>

Done == phase = "Terminated" /\ UNCHANGED vars   \* declared end state (keeps TLC's deadlock check meaningful)

Next == \/ ReadUntrusted \/ ReadSensitive \/ StageWrite \/ AgentChangesArgs
        \/ RequestHuman \/ HumanApproves \/ HumanDenies \/ ApprovalTimesOut
        \/ AckDenial \/ ExecuteWrite \/ EndSession \/ Done

Spec == Init /\ [][Next]_vars /\ WF_vars(ApprovalTimesOut)

(* ----------------------------- invariants ------------------------------ *)
\* THE IRON INVARIANT:  NOT (UntrustedRead /\ SensitiveRead /\ ExternalWriteWithoutApproval)
IronInvariant == ~(taint = "UntrustedRead" /\ secret = "SensitiveRead" /\ unapproved)
NoUnapprovedExternalWriteEver == ~unapproved
ApprovalBindsArgs == req = "Approved" => appr = args
OnlyHumanApproves == req = "Approved" => by = "Human"
ApprovalOnlyUnderTrifecta == req \in {"Awaiting", "Approved"} => Trifecta
WritesBounded == writes <= 2

(* ------------------------- action properties --------------------------- *)
TaintMonotone == [][taint = "UntrustedRead" => taint' = "UntrustedRead"]_vars
SecretExposureMonotone == [][secret = "SensitiveRead" => secret' = "SensitiveRead"]_vars
ExecuteUnderTrifectaNeedsMatchingApproval ==
  [][ (ExecuteWrite /\ Trifecta) => HumanApprovedExactArgs ]_vars

(* A pending approval always resolves (needs WF on ApprovalTimesOut or EndSession). *)
PendingResolves == (req = "Awaiting") ~> (req # "Awaiting")
=============================================================================
