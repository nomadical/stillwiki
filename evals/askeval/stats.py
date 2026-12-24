"""Small-sample statistics for eval results. Standard library only."""

from __future__ import annotations

import math
import random
from typing import Sequence

Z95 = 1.959963984540054


def wilson(successes: int, n: int, z: float = Z95) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion."""
    if n == 0:
        return (math.nan, math.nan)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar test.

    b = cases that pass in run A and fail in run B, c = the reverse. Cases
    that agree carry no information about which run is better.
    """
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * tail)


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile, q in [0, 100]."""
    if not values:
        return math.nan
    xs = sorted(values)
    pos = (len(xs) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def bootstrap_mean_ci(
    values: Sequence[float], n_boot: int = 10_000, seed: int = 0, alpha: float = 0.05
) -> tuple[float, float]:
    """Percentile bootstrap interval for a mean.

    Each value is one case's score (the share of its trials that passed), so
    resampling values resamples cases, not trials: repeated trials of one case
    are not independent evidence.
    """
    n = len(values)
    if n == 0:
        return (math.nan, math.nan)
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(n_boot))
    return (percentile(means, 100 * alpha / 2), percentile(means, 100 * (1 - alpha / 2)))


def paired_bootstrap_diff(
    a: Sequence[float], b: Sequence[float], n_boot: int = 10_000, seed: int = 0, alpha: float = 0.05
) -> tuple[float, float, float]:
    """Mean of (b - a) over paired cases, with a percentile bootstrap interval."""
    if len(a) != len(b):
        raise ValueError('paired samples must have the same length')
    diffs = [y - x for x, y in zip(a, b)]
    if not diffs:
        return (math.nan, math.nan, math.nan)
    lo, hi = bootstrap_mean_ci(diffs, n_boot=n_boot, seed=seed, alpha=alpha)
    return (sum(diffs) / len(diffs), lo, hi)


def cohen_kappa(a: Sequence[object], b: Sequence[object]) -> float:
    """Agreement between two raters, corrected for chance."""
    if len(a) != len(b):
        raise ValueError('raters must label the same items')
    n = len(a)
    if n == 0:
        return math.nan
    observed = sum(x == y for x, y in zip(a, b)) / n
    labels = set(a) | set(b)
    expected = sum((list(a).count(lab) / n) * (list(b).count(lab) / n) for lab in labels)
    if expected == 1:
        return 1.0
    return (observed - expected) / (1 - expected)
