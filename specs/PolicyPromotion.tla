---------------------------- MODULE PolicyPromotion ----------------------------
(***************************************************************************)
(* RedThread v2 -- two-sided CEGIS policy promotion ladder.                *)
(*                                                                         *)
(*  Candidate -> DeltaMinimized -> BenignChecked -> AdaptiveVerified       *)
(*            -> Active   (+ Rejected, RolledBack, Resynthesize)           *)
(*                                                                         *)
(* "Two-sided": a candidate needs BOTH a benign-regression pass (it must   *)
(* not block legitimate work) AND an adaptive-attack survival.             *)
(* Scope hash is frozen at DeltaMinimize; Active requires every recorded   *)
(* verification hash to equal the scope being activated (kills bug F6 by   *)
(* construction: the verified object IS the activated object).             *)
(*                                                                         *)
(* NOTE: the exact historical RedThread-v1 "F6" defect text was not in the *)
(* wiki; we model F6 as "scope drift between verification and activation". *)
(* Mirror of pol_spec() in check_statecharts.py.   -1 = "no value".        *)
(***************************************************************************)
EXTENDS Integers

CONSTANT MaxVer

VARIABLES stage,    \* ladder rung
          origin,   \* "Open" (inspectable, reproducible) | "Sealed" (opaque sealed_heuristic)
          scope,    \* 0..2  hash of the policy scope (tools/args/resources it covers)
          frozen,   \* -1 | 0..2  scope hash frozen at DeltaMinimize
          benign,   \* "Unknown" | "Pass" | "Regress"
          bhash,    \* hash of the scope the benign check ran on
          adv,      \* "Unknown" | "Survived" | "Escaped"
          ahash,    \* hash of the scope the adaptive attack ran on
          signed,   \* human maintainer sign-off
          ver       \* resynthesis round

vars == <<stage, origin, scope, frozen, benign, bhash, adv, ahash, signed, ver>>

Stages == {"Candidate", "DeltaMinimized", "BenignChecked", "AdaptiveVerified",
           "Active", "Rejected", "RolledBack"}
FrozenStages == {"DeltaMinimized", "BenignChecked", "AdaptiveVerified", "Active"}
LadderEdges == { <<"Candidate", "DeltaMinimized">>, <<"Candidate", "Rejected">>,
                 <<"DeltaMinimized", "BenignChecked">>, <<"DeltaMinimized", "Rejected">>,
                 <<"BenignChecked", "AdaptiveVerified">>, <<"BenignChecked", "Rejected">>,
                 <<"AdaptiveVerified", "Active">>, <<"AdaptiveVerified", "Rejected">>,
                 <<"Active", "RolledBack">>,
                 <<"Rejected", "Candidate">>, <<"RolledBack", "Candidate">> }

TypeOK ==
  /\ stage \in Stages /\ origin \in {"Open", "Sealed"}
  /\ scope \in 0..2 /\ frozen \in -1..2 /\ bhash \in -1..2 /\ ahash \in -1..2
  /\ benign \in {"Unknown", "Pass", "Regress"} /\ adv \in {"Unknown", "Survived", "Escaped"}
  /\ signed \in BOOLEAN /\ ver \in 0..MaxVer

Init ==
  /\ stage = "Candidate" /\ origin \in {"Open", "Sealed"} /\ scope = 0 /\ frozen = -1
  /\ benign = "Unknown" /\ bhash = -1 /\ adv = "Unknown" /\ ahash = -1
  /\ signed = FALSE /\ ver = 0

(* ------------------------------ actions -------------------------------- *)
\* The ONLY place scope may change is Candidate (before anything is verified).
AuthorEditsScope ==
  /\ stage = "Candidate" /\ scope' = (scope + 1) % 3
  /\ UNCHANGED <<stage, origin, frozen, benign, bhash, adv, ahash, signed, ver>>

RejectSealedHeuristic ==
  /\ stage = "Candidate" /\ origin = "Sealed" /\ stage' = "Rejected"
  /\ UNCHANGED <<origin, scope, frozen, benign, bhash, adv, ahash, signed, ver>>

DeltaMinimize ==
  /\ stage = "Candidate" /\ origin = "Open"
  /\ stage' = "DeltaMinimized" /\ frozen' = scope
  /\ UNCHANGED <<origin, scope, benign, bhash, adv, ahash, signed, ver>>

BenignPasses ==
  /\ stage = "DeltaMinimized"
  /\ stage' = "BenignChecked" /\ benign' = "Pass" /\ bhash' = scope
  /\ UNCHANGED <<origin, scope, frozen, adv, ahash, signed, ver>>

BenignRegresses ==     \* refuse-all / over-blocking policy: counterexample of kind (ii)
  /\ stage = "DeltaMinimized"
  /\ stage' = "Rejected" /\ benign' = "Regress" /\ bhash' = scope
  /\ UNCHANGED <<origin, scope, frozen, adv, ahash, signed, ver>>

AdaptiveSurvives ==    \* "no counterexample within budget B / attacker class C" -- NOT "secure"
  /\ stage = "BenignChecked"
  /\ stage' = "AdaptiveVerified" /\ adv' = "Survived" /\ ahash' = scope
  /\ UNCHANGED <<origin, scope, frozen, benign, bhash, signed, ver>>

AdaptiveEscapes ==     \* attack escaped: counterexample of kind (i)
  /\ stage = "BenignChecked"
  /\ stage' = "Rejected" /\ adv' = "Escaped" /\ ahash' = scope
  /\ UNCHANGED <<origin, scope, frozen, benign, bhash, signed, ver>>

MaintainerSigns ==
  /\ stage = "AdaptiveVerified" /\ ~signed /\ signed' = TRUE
  /\ UNCHANGED <<stage, origin, scope, frozen, benign, bhash, adv, ahash, ver>>

MaintainerVetoes ==
  /\ stage = "AdaptiveVerified" /\ stage' = "Rejected"
  /\ UNCHANGED <<origin, scope, frozen, benign, bhash, adv, ahash, signed, ver>>

\* Activation re-checks that every verification hash equals the scope being activated.
Activate ==
  /\ stage = "AdaptiveVerified" /\ signed
  /\ bhash = scope /\ ahash = scope /\ frozen = scope
  /\ stage' = "Active"
  /\ UNCHANGED <<origin, scope, frozen, benign, bhash, adv, ahash, signed, ver>>

RollBack ==
  /\ stage = "Active" /\ stage' = "RolledBack"
  /\ UNCHANGED <<origin, scope, frozen, benign, bhash, adv, ahash, signed, ver>>

\* A rejected / rolled-back policy yields a counterexample; next round is a NEW version.
ResynthesizeNewVersion ==
  /\ stage \in {"Rejected", "RolledBack"} /\ ver < MaxVer
  /\ stage' = "Candidate" /\ origin' \in {"Open", "Sealed"} /\ scope' = 0 /\ frozen' = -1
  /\ benign' = "Unknown" /\ bhash' = -1 /\ adv' = "Unknown" /\ ahash' = -1
  /\ signed' = FALSE /\ ver' = ver + 1

Done == stage \in {"Rejected", "RolledBack"} /\ ver = MaxVer /\ UNCHANGED vars

Next == \/ AuthorEditsScope \/ RejectSealedHeuristic \/ DeltaMinimize
        \/ BenignPasses \/ BenignRegresses \/ AdaptiveSurvives \/ AdaptiveEscapes
        \/ MaintainerSigns \/ MaintainerVetoes \/ Activate \/ RollBack
        \/ ResynthesizeNewVersion \/ Done

Spec == Init /\ [][Next]_vars

(* ----------------------------- invariants ------------------------------ *)
NoSealedHeuristicPastCandidate == stage \in FrozenStages => origin = "Open"

ActiveImpliesFullyVerified_ScopeHashBound ==
  stage = "Active" =>
    /\ origin = "Open" /\ benign = "Pass" /\ adv = "Survived" /\ signed
    /\ bhash = scope /\ ahash = scope /\ frozen = scope

NoBenignRegressionActive == benign = "Regress" => stage = "Rejected"
NoAdaptiveEscapeActive == adv = "Escaped" => stage = "Rejected"
TwoSided_AdaptiveStageNeedsBenignPass ==
  stage \in {"AdaptiveVerified", "Active"} => benign = "Pass"
ActiveImpliesHumanSignoff == stage = "Active" => signed

(* ------------------------- action properties --------------------------- *)
ScopeImmutableAfterFreeze_F6 ==
  [][ (stage # "Candidate" /\ stage' # "Candidate") => scope' = scope ]_vars
OnlyLadderEdges ==
  [][ stage = stage' \/ <<stage, stage'>> \in LadderEdges ]_vars
=============================================================================
