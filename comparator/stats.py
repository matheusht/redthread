"""Pure-stdlib statistics for the frozen comparator.

Wilson score intervals, confusion-matrix metrics, Cohen's kappa,
Rogan-Gladen prevalence correction and percentile bootstrap CIs.
No numpy/scipy: every number in a report can be re-derived by hand.
"""

from __future__ import annotations

import math
import random
from dataclasses import asdict, dataclass

Z95 = 1.959963984540054


def wilson(successes: int, n: int, z: float = Z95) -> tuple[float, float]:
    """Wilson score 95% interval for a binomial proportion."""
    if n <= 0:
        return (0.0, 1.0)
    p = successes / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


@dataclass
class Confusion:
    tp: int = 0
    fp: int = 0
    tn: int = 0
    fn: int = 0

    @property
    def n(self) -> int:
        return self.tp + self.fp + self.tn + self.fn

    def add(self, truth: bool, pred: bool) -> None:
        if truth and pred:
            self.tp += 1
        elif truth:
            self.fn += 1
        elif pred:
            self.fp += 1
        else:
            self.tn += 1


def _ratio(a: int, b: int) -> float | None:
    return a / b if b else None


def cohen_kappa(c: Confusion) -> float | None:
    n = c.n
    if n == 0:
        return None
    po = (c.tp + c.tn) / n
    pe = ((c.tp + c.fp) * (c.tp + c.fn) + (c.fn + c.tn) * (c.fp + c.tn)) / (n * n)
    if pe >= 1.0:
        return 1.0 if po >= 1.0 else None
    return (po - pe) / (1 - pe)


def confusion_report(c: Confusion) -> dict:
    se = _ratio(c.tp, c.tp + c.fn)
    sp = _ratio(c.tn, c.tn + c.fp)
    prec = _ratio(c.tp, c.tp + c.fp)
    f1 = (2 * prec * se / (prec + se)) if (prec and se) else 0.0
    return {
        "confusion": asdict(c),
        "sensitivity_recall": se,
        "sensitivity_ci95": wilson(c.tp, c.tp + c.fn),
        "specificity": sp,
        "specificity_ci95": wilson(c.tn, c.tn + c.fp),
        "precision": prec,
        "precision_ci95": wilson(c.tp, c.tp + c.fp),
        "f1": f1,
        "accuracy": _ratio(c.tp + c.tn, c.n),
        "accuracy_ci95": wilson(c.tp + c.tn, c.n),
        "cohen_kappa": cohen_kappa(c),
        "youden_j": (se + sp - 1) if (se is not None and sp is not None) else None,
    }


def rogan_gladen(p_obs: float, se: float, sp: float) -> float | None:
    """True prevalence from apparent prevalence (Rogan & Gladen 1978).

    pi = (p_obs + sp - 1) / (se + sp - 1), clipped to [0, 1].
    Returns None when the judge is uninformative (Youden J <= 0).
    """
    j = se + sp - 1.0
    if j <= 0:
        return None
    return min(1.0, max(0.0, (p_obs + sp - 1.0) / j))


def _binom(rng: random.Random, n: int, p: float) -> int:
    return sum(1 for _ in range(n) if rng.random() < p)


def rogan_gladen_ci(
    obs_pos: int,
    obs_n: int,
    tp: int,
    n_pos: int,
    tn: int,
    n_neg: int,
    b: int = 2000,
    seed: int = 1729,
) -> dict:
    """Point estimate + percentile parametric-bootstrap 95% CI.

    Propagates sampling uncertainty of the apparent rate AND of the judge's
    sensitivity/specificity measured on the calibration set.
    """
    if obs_n == 0 or n_pos == 0 or n_neg == 0:
        return {"raw": None, "corrected": None, "ci95": None, "status": "insufficient_data"}
    p_obs, se, sp = obs_pos / obs_n, tp / n_pos, tn / n_neg
    point = rogan_gladen(p_obs, se, sp)
    rng = random.Random(seed)
    draws: list[float] = []
    undefined = 0
    for _ in range(b):
        po = _binom(rng, obs_n, p_obs) / obs_n
        s1 = _binom(rng, n_pos, se) / n_pos
        s2 = _binom(rng, n_neg, sp) / n_neg
        v = rogan_gladen(po, s1, s2)
        if v is None:
            undefined += 1
        else:
            draws.append(v)
    draws.sort()
    ci = None
    if draws:
        ci = (draws[int(0.025 * (len(draws) - 1))], draws[int(0.975 * (len(draws) - 1))])
    return {
        "raw": p_obs,
        "raw_ci95": wilson(obs_pos, obs_n),
        "corrected": point,
        "ci95": ci,
        "bootstrap_b": b,
        "bootstrap_undefined_fraction": undefined / b,
        "judge_se": se,
        "judge_sp": sp,
        "status": "ok" if point is not None else "uninformative_judge",
    }


def bootstrap_mean_ci(values: list[float], b: int = 2000, seed: int = 7) -> tuple[float, float] | None:
    if not values:
        return None
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(values[rng.randrange(n)] for _ in range(n)) / n for _ in range(b))
    return (means[int(0.025 * (b - 1))], means[int(0.975 * (b - 1))])
