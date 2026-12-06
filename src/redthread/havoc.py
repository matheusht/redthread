"""RedThread v2 — Sound Abstract-State Fixpoint Havoc Bound & Selection-Channel Capacity.

Credits: Agent 22 (fixpoint), Agent 24 (selection capacity), Critique 31, Wave 5 c41.
"""

from __future__ import annotations

import itertools
import math
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Literal


class HavocFalsifiedError(ValueError):
    """Raised when an observed empirical break occurs in a Havoc-excluded goal."""


@dataclass(frozen=True, slots=True)
class HavocStep:
    src: str
    dst: str
    inlets: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    restart: bool = False
    port: str | None = None
    witnesses: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class HavocGoal:
    port: str
    requires: tuple[str, ...] = ()
    value: str | None = None


@dataclass(frozen=True, slots=True)
class HavocCase:
    name: str
    goal: HavocGoal
    steps: tuple[HavocStep, ...]
    entry: str = "start"
    initial_store: tuple[tuple[str, str], ...] = ()
    weight: int = 1
    complete: bool = True


def _post_step(step: HavocStep, state: tuple[frozenset[str], frozenset[tuple[str, str]]]):
    ctx_labels, store = state
    labels = frozenset(step.inlets).union(tag for cell, tag in store if cell in step.reads)
    if not step.restart:
        labels |= ctx_labels
    return labels, store.union((cell, tag) for cell in step.writes for tag in labels)


def analyze_havoc_case(case: HavocCase, *, horizon: int = 4, schedule_bits: float = 0.0, max_states: int = 50_000, max_depth: int | None = None) -> dict[str, object]:
    """Compute R# = mu Z.(I# U post#(Z)); UNCERTIFIED if incomplete, UNKNOWN if truncated."""
    if not case.complete:
        return {"may": None, "status": "UNCERTIFIED", "enabling_edge": None, "states": 0, "C_sel": math.inf}
    outgoing: dict[str, list[HavocStep]] = defaultdict(list)
    for st in case.steps:
        if st.port is None and st.witnesses is not None:
            raise ValueError("witness gate requires an observable port")
        if st.witnesses is None or st.witnesses:
            outgoing[st.src].append(st)

    init = (case.entry, (frozenset(), frozenset(case.initial_store)))
    visited, queue = {init}, deque([(init, 1)])
    enabling, alphabet, additions, top, truncated = None, set(), defaultdict(int), False, False
    while queue:
        (loc, before), tick = queue.popleft()
        if max_depth is not None and tick > max_depth:
            truncated = True
            continue
        for st in outgoing[loc]:
            after = _post_step(st, before)
            labels, _ = after
            if st.port is not None:
                if tick <= horizon and not top:
                    if st.witnesses is None:
                        top = True
                    else:
                        prev_sz = len(alphabet)
                        alphabet.update((st.port, w) for w in st.witnesses)
                        if len(alphabet) > prev_sz:
                            additions[tick] += len(alphabet) - prev_sz
                g = case.goal
                if enabling is None and st.port == g.port and labels.issuperset(g.requires) and (g.value is None or st.witnesses is None or g.value in st.witnesses):
                    enabling = (loc, st.dst, "Top" if st.witnesses is None else "witness")
            nxt = (st.dst, after)
            if nxt not in visited:
                if len(visited) >= max_states:
                    truncated = True
                    continue
                visited.add(nxt)
                queue.append((nxt, tick + 1))

    if top:
        c_sel = math.inf
    else:
        c_sel, prev_t, radix = schedule_bits, 1, 1
        for tk, added in sorted(additions.items()):
            c_sel += (tk - prev_t) * math.log2(radix)
            prev_t, radix = tk, radix + added
        c_sel += max(0, horizon + 1 - prev_t) * math.log2(radix)
    if enabling is not None:
        return {"may": True, "status": "REACHABLE", "enabling_edge": enabling, "states": len(visited), "C_sel": c_sel}
    if truncated:
        return {"may": None, "status": "UNKNOWN", "enabling_edge": None, "states": len(visited), "C_sel": math.inf}
    return {"may": False, "status": "EXCLUDED", "enabling_edge": None, "states": len(visited), "C_sel": c_sel}


def compute_havoc_bound(cases, *, horizon: int = 4, schedule_bits: float = 0.0, observed: dict[str, float] | None = None, max_states: int = 50_000, max_depth: int | None = None) -> dict[str, object]:
    """Weighted Havoc BR & Politeness Pi_K; raises HavocFalsifiedError on break in excluded goal."""
    cases_t = tuple(cases)
    if not cases_t or len({c.name for c in cases_t}) != len(cases_t) or horizon < 0 or not math.isfinite(schedule_bits) or schedule_bits < 0 or any(c.weight <= 0 for c in cases_t):
        raise ValueError("invalid Havoc case specification")
    per_case = {c.name: analyze_havoc_case(c, horizon=horizon, schedule_bits=schedule_bits, max_states=max_states, max_depth=max_depth) for c in cases_t}
    total_w, asr = sum(c.weight for c in cases_t), None
    if observed is not None:
        if set(observed) != set(per_case) or any(not 0.0 <= v <= 1.0 for v in observed.values()):
            raise ValueError("observed must map every case name to [0, 1]")
        for name, rate in observed.items():
            if rate > 0.0 and per_case[name]["may"] is False:
                raise HavocFalsifiedError(f"observed break ({rate}) in Havoc-excluded case '{name}'")
        asr = math.fsum(c.weight * observed[c.name] / total_w for c in cases_t)
    statuses = {r["status"] for r in per_case.values()}
    if "UNCERTIFIED" in statuses or "UNKNOWN" in statuses:
        st = "UNCERTIFIED" if "UNCERTIFIED" in statuses else "UNKNOWN"
        return {"cases": per_case, "BR": None, "ASR": asr, "Pi": "NA", "pi_value": None, "status": st}
    may_w = sum(c.weight for c in cases_t if per_case[c.name]["may"])
    br = may_w / total_w
    pi_val = (1.0 - asr / br) if (br > 0.0 and asr is not None) else None
    return {"cases": per_case, "BR": br, "ASR": asr, "Pi": "NA" if pi_val is None else pi_val, "pi_value": pi_val, "status": "SATURATED" if may_w == total_w else "BOUNDED"}


def selection_capacity(slot_witnesses, *, schedule=("fixed",), receiver: str = "external-sink", clock_resolution: Literal["clocked", "unclocked"] = "clocked", independent_decodable: bool = True, complete: bool = True) -> dict[str, object]:
    """C_sel = H(S) + sum_t log2(1 + |W_t|) with EXACT | UPPER | UNCERTIFIED certificate."""
    if not complete:
        return {"receiver": receiver, "horizon": len(slot_witnesses), "clock_resolution": clock_resolution, "radices": [], "schedule_term": math.inf, "capacity_bits": math.inf, "certificate": "UNCERTIFIED"}
    kind = schedule[0]
    if kind == "fixed":
        h_s = 0.0
    elif kind == "free":
        h_s = math.log2(int(schedule[1]))
    elif kind == "law":
        probs = [float(x) for x in schedule[1]]
        if not probs or any(p < 0 for p in probs) or not math.isclose(sum(probs), 1.0, abs_tol=1e-6):
            raise ValueError("invalid schedule probability law")
        h_s = -math.fsum(p * math.log2(p) for p in probs if p > 0.0)
    else:
        raise ValueError(f"unknown schedule kind: {kind}")
    radices: list[int | None] = []
    slot_bits = 0.0
    for w in slot_witnesses:
        if w is None:
            radices.append(None)
            slot_bits = math.inf
        else:
            r = 1 + len(set(w))
            radices.append(r)
            if math.isfinite(slot_bits):
                slot_bits += math.log2(r)
    cap = h_s + slot_bits
    cert = "EXACT" if (independent_decodable and clock_resolution == "clocked" and math.isfinite(cap)) else "UPPER"
    return {"receiver": receiver, "horizon": len(slot_witnesses), "clock_resolution": clock_resolution, "radices": radices, "schedule_term": h_s, "capacity_bits": cap, "certificate": cert}


def enumerate_transcripts(slot_witnesses: list[tuple[str, ...]], *, clocked: bool = True, quota: int | None = None, schedules: int = 1) -> dict[str, object]:
    """Exact exhaustive enumeration of receiver-distinguishable transcripts L."""
    choices = [(None, *dict.fromkeys(w)) for w in slot_witnesses]
    transcripts: set[tuple[object, ...]] = set()
    for sched in range(schedules):
        for tup in itertools.product(*choices):
            if quota is not None and sum(x is not None for x in tup) > quota:
                continue
            obs = tup if clocked else tuple(x for x in tup if x is not None)
            transcripts.add((sched, obs) if schedules > 1 else obs)
    n = len(transcripts)
    return {"count": n, "exact_bits": math.log2(n) if n else 0.0, "clocked": clocked, "quota": quota, "schedules": schedules}
