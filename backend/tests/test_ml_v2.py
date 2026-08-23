"""
Tests for the v2 recommender package (backend/ml).

These focus on the dependency-light, deterministic building blocks:
  - ranking metrics (ml.utils)
  - dataset helpers + the leak-free temporal split invariant (ml.data)
  - ANN index FAISS/numpy parity (ml.index)
  - MMR diversification (ml.pipeline)

Heavy modules are guarded with importorskip so the suite still runs in
environments where implicit / lightgbm / faiss are not installed.
"""

import os
import sys

import numpy as np
import pytest

os.environ.setdefault("APP_ENV", "test")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ============================================================ ml.utils metrics
from ml.utils import (  # noqa: E402
    bootstrap_ci,
    catalog_coverage,
    gini_exposure,
    map_at_k,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
)


def test_precision_and_recall_basic():
    recommended = [1, 2, 3, 4, 5]
    relevant = {2, 4, 9}
    # 2 of top-5 are relevant
    assert precision_at_k(recommended, relevant, 5) == pytest.approx(2 / 5)
    # 2 of 3 relevant were retrieved
    assert recall_at_k(recommended, relevant, 5) == pytest.approx(2 / 3)


def test_ndcg_perfect_and_zero():
    # Perfect ranking: all relevant items at the very top -> NDCG == 1.0
    assert ndcg_at_k([1, 2, 3], {1, 2, 3}, 3) == pytest.approx(1.0)
    # No hits -> 0.0
    assert ndcg_at_k([7, 8, 9], {1, 2, 3}, 3) == 0.0
    # Empty relevant set -> 0.0 (guard)
    assert ndcg_at_k([1, 2, 3], set(), 3) == 0.0


def test_ndcg_rewards_higher_ranks():
    relevant = {1}
    top = ndcg_at_k([1, 2, 3, 4], relevant, 4)
    bottom = ndcg_at_k([2, 3, 4, 1], relevant, 4)
    assert top > bottom


def test_map_at_k():
    # relevant hits at ranks 1 and 3 -> AP = (1/1 + 2/3) / 2
    assert map_at_k([1, 9, 2, 8], {1, 2}, 4) == pytest.approx((1.0 + 2 / 3) / 2)


def test_catalog_coverage_and_gini_bounds():
    assert catalog_coverage([1, 1, 2, 3], 10) == pytest.approx(0.3)
    # Perfectly equal exposure -> Gini ~ 0
    assert gini_exposure([5, 5, 5, 5]) == pytest.approx(0.0, abs=1e-9)
    # One item hogs exposure -> Gini close to 1 (but < 1)
    assert 0.6 < gini_exposure([0, 0, 0, 100]) < 1.0


def test_bootstrap_ci_brackets_mean():
    values = [0.1, 0.2, 0.3, 0.4, 0.5]
    mean, lo, hi = bootstrap_ci(values, n_boot=200, seed=1)
    assert mean == pytest.approx(np.mean(values))
    assert lo <= mean <= hi


# ============================================================ ml.data helpers
from ml.data import _five_core_filter, _parse_price  # noqa: E402
import pandas as pd  # noqa: E402


def test_parse_price_variants():
    assert _parse_price("$3.99 - $5.99") == pytest.approx(3.99)
    assert _parse_price("1,299") == pytest.approx(1299.0)
    assert np.isnan(_parse_price("nan"))
    assert np.isnan(_parse_price(None))


def test_five_core_filter_drops_sparse_users_and_items():
    # user u_dense interacts with 5 shared items; everyone else is sparse.
    rows = []
    dense_items = [f"i{n}" for n in range(5)]
    for it in dense_items:
        # each dense item needs >= 5 interactions to survive
        for u in range(5):
            rows.append({"user_key": f"udense{u}", "item_key": it})
    # a sparse user with a single lonely item
    rows.append({"user_key": "usparse", "item_key": "lonely"})
    df = pd.DataFrame(rows)

    filtered = _five_core_filter(df, min_u=5, min_i=5)
    assert "usparse" not in set(filtered["user_key"])
    assert "lonely" not in set(filtered["item_key"])
    # dense users survive (they each have 5 interactions across dense items)
    assert set(filtered["item_key"]) == set(dense_items)


# ============================================================ ml.index parity
def test_item_index_matches_bruteforce_topk():
    from ml.index import ItemIndex

    rng = np.random.default_rng(0)
    vectors = rng.standard_normal((200, 16)).astype(np.float32)
    # L2-normalise so inner product == cosine
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)

    index = ItemIndex(vectors)
    query = vectors[7]
    scores, ids = index.search(query, k=5)

    brute = np.argsort(-(vectors @ query))[:5]
    # The top hit must be the query item itself and the set must match brute force.
    assert ids[0][0] == 7
    assert set(ids[0].tolist()) == set(brute.tolist())


# ============================================================ ml.pipeline MMR
def test_mmr_diversify_selects_k_unique_and_top_first():
    pytest.importorskip("numpy")
    from ml.pipeline import mmr_diversify

    # 6 candidate items with 4-d unit vectors; two near-duplicate clusters.
    item_vectors = np.array(
        [
            [1.0, 0.0, 0.0, 0.0],
            [0.99, 0.01, 0.0, 0.0],   # near-duplicate of item 0
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.99, 0.01, 0.0],   # near-duplicate of item 2
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float32,
    )
    candidates = np.array([0, 1, 2, 3, 4, 5], dtype=np.int32)
    scores = np.array([1.0, 0.95, 0.9, 0.85, 0.5, 0.4], dtype=np.float32)

    selected = mmr_diversify(candidates, scores, item_vectors, k=3, lambda_=0.7)
    assert len(selected) == 3
    assert len(set(selected.tolist())) == 3
    # Highest-relevance item is always picked first by MMR.
    assert selected[0] == 0

    # With a diversity-heavy lambda, the near-duplicate of item 0 (item 1)
    # must be penalised and not chosen as the second pick.
    diverse = mmr_diversify(candidates, scores, item_vectors, k=3, lambda_=0.1)
    assert diverse[0] == 0
    assert diverse[1] != 1


# ============================================================ v2 serving (guarded)
_ARTIFACT_DIR = os.path.join(os.path.dirname(__file__), "..", "ml_artifacts")
_HAS_ARTIFACTS = all(
    os.path.exists(os.path.join(_ARTIFACT_DIR, f))
    for f in ("dataset.pkl", "als_model.pkl", "content_model.pkl", "feature_store.pkl")
)


@pytest.mark.skipif(not _HAS_ARTIFACTS, reason="v2 artefacts not built")
def test_recommend_for_seeds_and_popularity():
    from ml.pipeline import RecommenderV2

    rec = RecommenderV2().load()

    # popularity fallback (no usable seeds)
    pop = rec.popularity_items(5)
    assert len(pop) == 5

    # seed fold-in returns k items, excludes the seeds, and has product fields
    seeds = rec.items_df["item_key"].head(3).tolist()
    recs = rec.recommend_for_seeds(seeds, k=5)
    assert len(recs) == 5
    assert set(r["item_key"] for r in recs).isdisjoint(set(seeds))
    assert "title" in recs[0] and "rec_score" in recs[0]

    # unknown seed keys -> popularity fallback, not a crash
    fallback = rec.recommend_for_seeds(["__not_a_real_asin__"], k=5)
    assert len(fallback) == 5
