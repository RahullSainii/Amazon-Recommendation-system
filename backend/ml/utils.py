"""
Ranking metrics and evaluation helpers.

All metrics operate on:
  recommended: list of item_ids (length K, order = rank)
  relevant:    set  of item_ids the user actually interacted with in the held-out window

Metrics implemented:
  precision_at_k, recall_at_k, ndcg_at_k, map_at_k, hit_at_k, mrr_at_k
  catalog_coverage, gini_exposure
  bootstrap_ci over any per-user metric list
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

import numpy as np


# --------------------------------------------------------------- per-user metrics
def _hits(recommended: Sequence, relevant: set) -> list[int]:
    return [1 if p in relevant else 0 for p in recommended]


def precision_at_k(recommended: Sequence, relevant: set, k: int) -> float:
    if k <= 0:
        return 0.0
    hits = _hits(recommended[:k], relevant)
    return sum(hits) / k


def recall_at_k(recommended: Sequence, relevant: set, k: int) -> float:
    if not relevant:
        return 0.0
    hits = _hits(recommended[:k], relevant)
    return sum(hits) / len(relevant)


def hit_at_k(recommended: Sequence, relevant: set, k: int) -> float:
    return 1.0 if any(p in relevant for p in recommended[:k]) else 0.0


def mrr_at_k(recommended: Sequence, relevant: set, k: int) -> float:
    for i, p in enumerate(recommended[:k]):
        if p in relevant:
            return 1.0 / (i + 1)
    return 0.0


def ndcg_at_k(recommended: Sequence, relevant: set, k: int) -> float:
    """Binary-relevance NDCG@K.  IDCG = sum over min(K, |relevant|)."""
    if not relevant or k <= 0:
        return 0.0
    hits = _hits(recommended[:k], relevant)
    dcg = sum(h / math.log2(i + 2) for i, h in enumerate(hits))
    ideal_hits = min(len(relevant), k)
    idcg = sum(1.0 / math.log2(i + 2) for i in range(ideal_hits))
    return dcg / idcg if idcg > 0 else 0.0


def map_at_k(recommended: Sequence, relevant: set, k: int) -> float:
    """Mean Average Precision @ K for a single user."""
    if not relevant:
        return 0.0
    hits = 0
    ap = 0.0
    for i, p in enumerate(recommended[:k]):
        if p in relevant:
            hits += 1
            ap += hits / (i + 1)
    return ap / min(len(relevant), k)


# --------------------------------------------------------------- corpus metrics
def catalog_coverage(all_recommended: Iterable, catalog_size: int) -> float:
    if catalog_size <= 0:
        return 0.0
    return len(set(all_recommended)) / catalog_size


def gini_exposure(exposure_counts: Iterable[int]) -> float:
    """
    Gini coefficient of item exposure.  0 = perfectly equal exposure across items,
    1 = one item hogs all exposure.  Long-tail-friendly systems have low Gini.
    """
    counts = np.asarray(list(exposure_counts), dtype=np.float64)
    if counts.size == 0 or counts.sum() == 0:
        return 0.0
    counts = np.sort(counts)
    n = counts.size
    cum = np.cumsum(counts)
    return float((2.0 * np.sum((np.arange(1, n + 1)) * counts) - (n + 1) * cum[-1]) / (n * cum[-1]))


# --------------------------------------------------------------- statistics
def bootstrap_ci(
    per_user_values: Sequence[float],
    n_boot: int = 1000,
    alpha: float = 0.05,
    seed: int = 0,
) -> tuple[float, float, float]:
    """
    Return (mean, lower_ci, upper_ci) using percentile bootstrap over users.
    """
    arr = np.asarray(per_user_values, dtype=np.float64)
    if arr.size == 0:
        return 0.0, 0.0, 0.0
    rng = np.random.default_rng(seed)
    n = arr.size
    means = np.empty(n_boot, dtype=np.float64)
    for i in range(n_boot):
        idx = rng.integers(0, n, size=n)
        means[i] = arr[idx].mean()
    lo = float(np.quantile(means, alpha / 2))
    hi = float(np.quantile(means, 1 - alpha / 2))
    return float(arr.mean()), lo, hi


# --------------------------------------------------------------- convenience
def score_user(
    recommended: Sequence,
    relevant: set,
    k: int = 10,
) -> dict:
    """One-call all-metrics scoring for a single user."""
    return {
        "precision": precision_at_k(recommended, relevant, k),
        "recall": recall_at_k(recommended, relevant, k),
        "ndcg": ndcg_at_k(recommended, relevant, k),
        "map": map_at_k(recommended, relevant, k),
        "hit": hit_at_k(recommended, relevant, k),
        "mrr": mrr_at_k(recommended, relevant, k),
    }
