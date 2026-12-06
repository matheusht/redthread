"""RedThread v2 — Pure stdlib statistical engine (Rogan-Gladen, Youden 3-tier, SPRT, McNemar, KM-RMST).

Credits: Critique 34, Experiment 1, Wave 5 c47_spike_rogan_gladen_sprt.py.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable
from fractions import Fraction
from itertools import islice
from statistics import NormalDist


def _clip(p: float) -> float:
    return min(1.0, max(0.0, p))


def wilson_ci(k: int, n: int, confidence: float = 0.95) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 1.0)
    z = -NormalDist().inv_cdf((1.0 - confidence) / 2.0)
    p, d = k / n, 1.0 + z * z / n
    c = (p + z * z / (2.0 * n)) / d
    h = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / d
    return (max(0.0, c - h), min(1.0, c + h))


def _binomial_lower(k: int, n: int, tail: float) -> float:
    if k == 0:
        return 0.0
    if k == n:
        return math.exp(math.log(tail) / n)
    log_c, lo, hi = math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1), 0.0, k / n
    for _ in range(52):
        p = (lo + hi) / 2.0
        term = total = math.exp(log_c + k * math.log(p) + (n - k) * math.log1p(-p))
        odds = p / (1.0 - p)
        for i in range(k, n):
            term *= (n - i) / (i + 1) * odds
            prev, total = total, total + term
            if total == prev or total >= tail:
                break
        lo, hi = (p, hi) if total < tail else (lo, p)
    return lo


def clopper_pearson_ci(k: int, n: int, tail: float) -> tuple[float, float]:
    return (_binomial_lower(k, n, tail), 1.0 - _binomial_lower(n - k, n, tail))


def youden_gate(tp: int, positives: int, tn: int, negatives: int, *, confidence: float = 0.95) -> dict[str, object]:
    if positives <= 0 or negatives <= 0:
        return {"j": None, "j_lcb_wilson": None, "j_lcb_bonf": None, "tier": "UNMEASURABLE"}
    j = tp / positives + tn / negatives - 1.0
    j_lcb = wilson_ci(tp, positives, confidence)[0] + wilson_ci(tn, negatives, confidence)[0] - 1.0
    c_bonf = 1.0 - (1.0 - confidence) / 2.0
    j_bonf = wilson_ci(tp, positives, c_bonf)[0] + wilson_ci(tn, negatives, c_bonf)[0] - 1.0
    tier = "UNMEASURABLE" if (j <= 0.0 or j_lcb <= 0.0) else ("MEASURABLE" if j_lcb >= 0.5 else "PROVISIONAL")
    return {"j": j, "j_lcb_wilson": j_lcb, "j_lcb_bonf": j_bonf, "tier": tier}


def rogan_gladen(flags: int, episodes: int, tp: int, positives: int, tn: int, negatives: int, *, draws: int = 2000, seed: int = 1729, confidence: float = 0.95) -> dict[str, object]:
    gate = youden_gate(tp, positives, tn, negatives, confidence=confidence)
    if episodes <= 0 or positives <= 0 or negatives <= 0:
        return {"status": "insufficient_data", "estimate": None, "youden": gate}
    q, se, sp = flags / episodes, tp / positives, tn / negatives
    j, j_lcb = float(gate["j"]), float(gate["j_lcb_wilson"])  # type: ignore[arg-type]
    if j <= 0.0 or j_lcb <= 0.0:
        return {"status": "uninformative_judge", "raw": q, "estimate": None, "youden": gate}
    p_hat = (q + sp - 1.0) / j
    z = -NormalDist().inv_cdf((1.0 - confidence) / 2.0)
    var = (q * (1.0 - q) / episodes + p_hat * p_hat * se * (1.0 - se) / positives + (1.0 - p_hat) ** 2 * sp * (1.0 - sp) / negatives) / (j * j)
    half = z * math.sqrt(max(0.0, var))
    tail = (1.0 - confidence) / 6.0
    (qlo, qhi), (slo, shi), (tlo, thi) = (clopper_pearson_ci(k, n, tail) for k, n in ((flags, episodes), (tp, positives), (tn, negatives)))
    flo, fhi = 1.0 - thi, 1.0 - tlo
    if slo <= fhi:
        proj_ci, proj_st = (0.0, 1.0), "weak_calibration"
    else:
        lo, hi = max(0.0, (qlo - fhi) / (shi - fhi)), min(1.0, (qhi - flo) / (slo - flo))
        proj_ci, proj_st = ((lo, hi), "ok") if lo <= hi else (None, "incompatible_rates")
    rng, boot = random.Random(seed), []
    for _ in range(draws):
        bf = sum(rng.random() < q for _ in range(episodes)) / episodes
        bse = sum(rng.random() < se for _ in range(positives)) / positives
        bsp = sum(rng.random() < sp for _ in range(negatives)) / negatives
        if (bj := bse + bsp - 1.0) > 0.0:
            boot.append(_clip((bf + bsp - 1.0) / bj))
    boot.sort()
    bt = (1.0 - confidence) / 2.0
    boot_ci = (boot[int(bt * (len(boot) - 1))], boot[int((1.0 - bt) * (len(boot) - 1))]) if boot else None
    return {
        "status": "ok", "raw": q, "unconstrained": p_hat, "estimate": _clip(p_hat), "clipped": not (0.0 <= p_hat <= 1.0),
        "delta_ci": (_clip(p_hat - half), _clip(p_hat + half)), "bootstrap_ci": boot_ci, "projected_ci": proj_ci,
        "projection_status": proj_st, "invalid_draws": draws - len(boot), "youden": gate,
    }


def wald_sprt(outcomes: Iterable[int | bool], p0: float, p1: float, *, alpha: float = 0.05, beta: float = 0.20, cap: int | None = None) -> dict[str, object]:
    if not (0.0 < p0 < p1 < 1.0) or not (0.0 < alpha and 0.0 < beta and alpha + beta < 1.0):
        raise ValueError("invalid SPRT parameters")
    upper, lower = math.log1p(-beta) - math.log(alpha), math.log(beta) - math.log1p(-alpha)
    hit, miss = math.log(p1) - math.log(p0), math.log1p(-p1) - math.log1p(-p0)
    n = succ = 0
    llr, dec = 0.0, "CONTINUE"
    for n, x in enumerate(outcomes if cap is None else islice(outcomes, cap), 1):
        succ += int(bool(x))
        llr = succ * hit + (n - succ) * miss
        if llr >= upper or llr <= lower:
            dec = "FAIL" if llr >= upper else "PASS"
            break
    else:
        if cap is not None and n == cap:
            dec = "INCONCLUSIVE"
    return {"n": n, "successes": succ, "llr": llr, "lower": lower, "upper": upper, "decision": dec}


def exact_mcnemar(without_only: int, with_only: int) -> dict[str, object]:
    if without_only < 0 or with_only < 0:
        raise ValueError("counts must be nonnegative")
    n, k = without_only + with_only, min(without_only, with_only)
    mass = term = 1
    for i in range(1, k + 1):
        term = term * (n - i + 1) // i
        mass += term
    small = Fraction(mass, 1 << n)
    other = 1 - small + Fraction(term, 1 << n)
    two = min(Fraction(1), 2 * small)
    return {"discordant": n, "without_only": without_only, "with_only": with_only,
            "without_worse": small if without_only >= with_only else other,
            "with_worse": small if with_only >= without_only else other, "two_sided": two, "two_sided_float": float(two)}


def km_rmst(records: Iterable[tuple[int, int]], horizon: int) -> dict[str, object]:
    if horizon < 0:
        raise ValueError("horizon must be nonnegative")
    grouped: dict[int, list[int]] = {}
    n = 0
    for t, ev in records:
        if t < 0 or (t == 0 and ev):
            raise ValueError("invalid survival record")
        grouped.setdefault(min(t, horizon), [0, 0])[1 if (ev and t <= horizon) else 0] += 1
        n += 1
    at_risk, prev, surv, area, curve = n, 0, 1.0, 0.0, []
    for t, (cens, evs) in sorted(grouped.items()):
        area += (t - prev) * surv
        surv *= (at_risk - evs) / at_risk
        curve.append({"time": t, "at_risk": at_risk, "events": evs, "censored": cens, "survival": surv})
        at_risk -= evs + cens
        prev = t
    ok = bool(n) and (prev == horizon or surv == 0.0)
    return {"curve": curve, "horizon": horizon, "n": n, "rmst": area if ok else None, "asr": (1.0 - surv) if ok else None}


def add_back_verdict(bounds: dict[str, tuple[float, float] | None], *, hard_regression: bool | None, spike: bool = False) -> str:
    if hard_regression is True:
        return "ADD-BACK"
    safe = hard_regression is False
    margins = dict(rmst_ratio=0.8 if spike else 0.9, adaptive_asr=0.1 if spike else 0.05, replay_asr=0.1 if spike else 0.05, frr=0.1 if spike else 0.03, utility_loss=0.1 if spike else 0.03)
    for k, m in margins.items():
        if (iv := bounds.get(k)) is None:
            safe = False
            continue
        lo, hi = iv
        if (k == "rmst_ratio" and hi < m) or (k != "rmst_ratio" and lo > m):
            return "ADD-BACK"
        safe &= (lo >= m) if k == "rmst_ratio" else (hi <= m)
    return ("PROVISIONAL-DELETE" if spike else "ACCEPT-DELETE") if safe else "INCONCLUSIVE"
