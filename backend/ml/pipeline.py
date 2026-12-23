"""
RecommenderV2 orchestrator.

Serving pipeline:

    request(user_id, k=10)
        |
        v
    ┌── cold-start? ───────────────────────────────────────────┐
    │  YES (user not in train ID space)                        │
    │    -> if seed items provided: content-based ANN over seeds│
    │    -> else: popularity fallback                          │
    │  NO  (warm user)                                         │
    │    step 1: retrieve N=200 candidates                     │
    │       - FAISS ANN over ALS user_factor  (top 200)        │
    │       - union with content-based top 50 from user_profile │
    │    step 2: filter out items already in user_history      │
    │    step 3: LightGBM LambdaRank score candidates          │
    │    step 4: MMR diversification (lambda=0.7) over top ~50 │
    │    step 5: return top K                                  │
    └──────────────────────────────────────────────────────────┘

Artefacts are lazy-loaded from disk on first request.
"""
from __future__ import annotations

import json
import logging
import os
import pickle
import time
from dataclasses import asdict

import numpy as np
import pandas as pd

from . import ARTIFACTS_VERSION
from .als_model import ALSRetriever
from .content_model import ContentModel
from .data import ARTIFACT_DIR, load_dataset
from .index import ItemIndex
from .ranker import FeatureStore, Ranker

logger = logging.getLogger(__name__)

PIPELINE_META_JSON = os.path.join(ARTIFACT_DIR, "pipeline_meta.json")
FEATURE_STORE_PKL = os.path.join(ARTIFACT_DIR, "feature_store.pkl")


# ============================================================ MMR
def mmr_diversify(
    candidates: np.ndarray,
    scores: np.ndarray,
    item_vectors: np.ndarray,
    k: int,
    lambda_: float = 0.7,
) -> np.ndarray:
    """Greedy Maximal Marginal Relevance selection to trade relevance for diversity."""
    n = len(candidates)
    if n == 0:
        return candidates
    k = min(k, n)

    # Normalize relevance to [0, 1] for stable MMR arithmetic.
    lo, hi = float(scores.min()), float(scores.max())
    rel = (scores - lo) / (hi - lo) if hi > lo else np.zeros(n, dtype=np.float32)

    vecs = item_vectors[candidates]  # (n, d), assumed L2-normalised
    sim_to_selected = np.zeros(n, dtype=np.float32)

    selected_idx: list[int] = []
    remaining = np.arange(n)

    for _ in range(k):
        mmr = lambda_ * rel[remaining] - (1.0 - lambda_) * sim_to_selected[remaining]
        pick_local = int(np.argmax(mmr))
        pick_global = int(remaining[pick_local])
        selected_idx.append(pick_global)
        # update max-sim of remaining items w.r.t. selected set
        new_sim = vecs @ vecs[pick_global]
        sim_to_selected = np.maximum(sim_to_selected, new_sim)
        remaining = np.delete(remaining, pick_local)

    return candidates[np.array(selected_idx, dtype=np.int32)]


# ============================================================ pipeline
class RecommenderV2:
    """
    High-level entry point.  Load once, call `recommend(user_id, k)` per request.
    """

    def __init__(self):
        self.dataset: dict | None = None
        self.items_df: pd.DataFrame | None = None

        self.content: ContentModel | None = None
        self.als: ALSRetriever | None = None
        self.index_als: ItemIndex | None = None
        self.index_content: ItemIndex | None = None
        self.store: FeatureStore | None = None
        self.ranker: Ranker | None = None

        # popularity ordering, used for cold-start fallback
        self._popularity_order: np.ndarray | None = None

        # last-train metadata
        self.meta: dict = {}

    # ---------------------------------------------------------- ready
    def is_loaded(self) -> bool:
        return all([
            self.dataset is not None,
            self.content is not None,
            self.als is not None,
            self.index_als is not None,
            self._popularity_order is not None,
        ])

    # ---------------------------------------------------------- fit
    def fit(
        self,
        content_dim: int = 64,
        als_factors: int = 64,
        als_iterations: int = 20,
        als_alpha: float = 40.0,
        ranker_negatives: int = 8,
        ranker_estimators: int = 300,
    ) -> "RecommenderV2":
        t0 = time.time()
        self.dataset = load_dataset()
        train = self.dataset["train"]
        self.items_df = self.dataset["items"]
        n_users = self.dataset["stats"]["n_users"]
        n_items = self.dataset["stats"]["n_items"]
        split_ts = int(self.dataset["split_ts"])

        # 1. content
        self.content = ContentModel(embed_dim=content_dim).fit(self.items_df)
        self.content.save()

        # 2. ALS
        self.als = ALSRetriever(
            factors=als_factors,
            iterations=als_iterations,
            alpha=als_alpha,
        ).fit(train, n_users=n_users, n_items=n_items)
        self.als.save()

        # 3. FAISS indices
        self.index_als = ItemIndex(self.als.item_factors)
        self.index_als.save(os.path.join(ARTIFACT_DIR, "faiss_index_als.pkl"))

        self.index_content = ItemIndex(self.content.item_embeddings)
        self.index_content.save(os.path.join(ARTIFACT_DIR, "faiss_index_content.pkl"))

        # 4. feature store
        self.store = FeatureStore.build(train, self.items_df, self.content, split_ts)
        with open(FEATURE_STORE_PKL, "wb") as f:
            pickle.dump(self.store, f, protocol=pickle.HIGHEST_PROTOCOL)

        # 5. LightGBM ranker
        self.ranker = Ranker(
            n_negatives=ranker_negatives,
            n_estimators=ranker_estimators,
        ).fit(train, n_items, self.store, self.als, self.content)
        self.ranker.save()

        # 6. popularity order for cold-start
        self._popularity_order = np.argsort(-self.store.popularity).astype(np.int32)

        # 7. meta
        self.meta = {
            "artifacts_version": ARTIFACTS_VERSION,
            "elapsed_sec": round(time.time() - t0, 2),
            "content_dim": content_dim,
            "als_factors": als_factors,
            "als_iterations": als_iterations,
            "als_alpha": als_alpha,
            "als_backend": self.als.backend,
            "ranker_enabled": self.ranker.model is not None,
            "ranker_estimators": ranker_estimators,
            "dataset_stats": self.dataset["stats"],
        }
        with open(PIPELINE_META_JSON, "w", encoding="utf-8") as f:
            json.dump(self.meta, f, indent=2, default=str)
        logger.info("Pipeline: fit complete in %.1fs", self.meta["elapsed_sec"])
        return self

    # ---------------------------------------------------------- load
    def load(self) -> "RecommenderV2":
        self.dataset = load_dataset()
        self.items_df = self.dataset["items"]
        self.content = ContentModel.load()
        self.als = ALSRetriever.load()
        self.index_als = ItemIndex.load(os.path.join(ARTIFACT_DIR, "faiss_index_als.pkl"))
        try:
            self.index_content = ItemIndex.load(os.path.join(ARTIFACT_DIR, "faiss_index_content.pkl"))
        except FileNotFoundError:
            self.index_content = ItemIndex(self.content.item_embeddings)
        with open(FEATURE_STORE_PKL, "rb") as f:
            self.store = pickle.load(f)
        self.ranker = Ranker.load()
        self._popularity_order = np.argsort(-self.store.popularity).astype(np.int32)
        if os.path.exists(PIPELINE_META_JSON):
            with open(PIPELINE_META_JSON, "r", encoding="utf-8") as f:
                self.meta = json.load(f)
        logger.info("Pipeline: loaded artefacts (version %s, ALS backend %s).",
                    self.meta.get("artifacts_version", "?"), self.als.backend)
        return self

    # ---------------------------------------------------------- recommend
    def recommend(
        self,
        user_id: int,
        k: int = 10,
        n_candidates: int = 500,
        n_content_candidates: int = 100,
        n_pop_candidates: int = 200,
        diversify: bool = True,
        exclude_seen: bool = True,
        mmr_lambda: float = 0.9,
        use_ranker: bool = False,
    ) -> list[dict]:
        """
        Serving pipeline. By default candidates are scored by the ALS model,
        which our offline evaluation found to be the strongest ranker on this
        data (the LightGBM re-ranker is available via ``use_ranker=True`` but did
        not beat ALS — see docs/EVALUATION.md).
        """
        assert self.is_loaded(), "Call .fit() or .load() first"

        # -------- cold-start (unknown user)
        if user_id is None or user_id < 0 or user_id >= self.als.n_users:
            top = self._popularity_order[:k]
            return self._format_output(top, np.linspace(1.0, 0.5, len(top)),
                                       strategy="cold_start_popularity")

        # -------- retrieval: ALS ANN  ∪  content ANN  ∪  popularity
        u_vec = self.als.user_vector(user_id)
        scores_a, cand_a = self.index_als.search(u_vec, n_candidates)
        candidates = cand_a[0]

        prof = self.store.user_content_profile.get(int(user_id)) if self.store is not None else None
        if prof is not None and np.any(prof):
            _, cand_c = self.index_content.search(prof, n_content_candidates)
            candidates = np.union1d(candidates, cand_c[0])

        if n_pop_candidates > 0 and self._popularity_order is not None:
            candidates = np.union1d(candidates, self._popularity_order[:n_pop_candidates])

        # -------- filter seen
        if exclude_seen and self.store is not None:
            seen = self.store.user_history.get(int(user_id), np.empty(0, dtype=np.int32))
            candidates = np.setdiff1d(candidates, seen, assume_unique=False)

        if len(candidates) == 0:
            top = self._popularity_order[:k]
            return self._format_output(top, np.linspace(1.0, 0.5, len(top)),
                                       strategy="cold_start_no_candidates")

        # -------- rank
        if use_ranker and self.ranker is not None and self.ranker.model is not None:
            scores = self.ranker.score(int(user_id), candidates, self.store, self.als, self.content)
            strategy = "hybrid_ranker"
        else:
            als_scores = self.als.score(int(user_id), candidates)
            scores = als_scores if als_scores is not None else np.zeros(len(candidates), dtype=np.float32)
            strategy = "als_hybrid"

        order = np.argsort(-scores)
        top_pool = candidates[order[: max(k * 4, 40)]]
        top_scores = scores[order[: max(k * 4, 40)]]

        # -------- diversify (MMR)
        if diversify and self.content.item_embeddings is not None:
            selected = mmr_diversify(
                top_pool, top_scores, self.content.item_embeddings, k=k, lambda_=mmr_lambda,
            )
            score_by_item = dict(zip(top_pool.tolist(), top_scores.tolist()))
            final_scores = np.array([score_by_item[i] for i in selected], dtype=np.float32)
        else:
            selected = top_pool[:k]
            final_scores = top_scores[:k]

        return self._format_output(selected, final_scores, strategy=strategy)

    # ---------------------------------------------------------- seed / cold-start serving
    def _key_to_id(self) -> dict:
        if getattr(self, "_k2i", None) is None:
            self._k2i = dict(
                zip(self.items_df["item_key"].tolist(), self.items_df["item_id"].tolist())
            )
        return self._k2i

    def recommend_for_seeds(
        self,
        seed_item_keys,
        k: int = 10,
        n_candidates: int = 500,
        n_pop_candidates: int = 200,
        diversify: bool = False,
        mmr_lambda: float = 0.9,
        weights=None,
        allowed_keys=None,
    ) -> list[dict]:
        """
        Recommend for a user who is NOT in the training ID space (e.g. a real app
        signup) but has interacted with catalog items. We fold their seed items
        into a pseudo user-vector (mean of ALS item factors) and retrieve/score
        against it. Falls back to popularity when there are no usable seeds.
        """
        assert self.is_loaded(), "Call .fit() or .load() first"
        k2i = self._key_to_id()
        seed_ids = sorted({k2i[s] for s in (seed_item_keys or []) if s in k2i})

        if not seed_ids:
            return self.popularity_items(k)

        seed_arr = np.asarray(seed_ids, dtype=np.int32)
        vectors = self.als.item_factors[seed_arr]
        if weights:
            by_id = {k2i[key]: value for key, value in weights.items() if key in k2i}
            u = np.average(vectors, axis=0, weights=[by_id.get(i, 1) for i in seed_ids]).astype(np.float32)
        else:
            u = vectors.mean(axis=0)

        if allowed_keys is not None:
            # Score the section directly so smaller collections can fill a page.
            candidates = np.asarray([k2i[key] for key in allowed_keys if key in k2i], dtype=np.int32)
        else:
            _, cand = self.index_als.search(u, n_candidates)
            candidates = cand[0]
            if n_pop_candidates > 0 and self._popularity_order is not None:
                candidates = np.union1d(candidates, self._popularity_order[:n_pop_candidates])
        candidates = np.setdiff1d(candidates, seed_arr, assume_unique=False)
        if len(candidates) == 0:
            return self.popularity_items(k)

        scores = self.als.item_factors[candidates] @ u
        order = np.argsort(-scores)
        top_pool = candidates[order[: max(k * 4, 40)]]
        top_scores = scores[order[: max(k * 4, 40)]]

        if diversify and self.content.item_embeddings is not None:
            selected = mmr_diversify(
                top_pool, top_scores, self.content.item_embeddings, k=k, lambda_=mmr_lambda,
            )
            score_by_item = dict(zip(top_pool.tolist(), top_scores.tolist()))
            final_scores = np.array([score_by_item[i] for i in selected], dtype=np.float32)
        else:
            selected = top_pool[:k]
            final_scores = top_scores[:k]

        return self._format_output(selected, final_scores, strategy="als_seed_foldin")

    def popularity_items(self, k: int = 10) -> list[dict]:
        top = self._popularity_order[:k]
        return self._format_output(top, np.linspace(1.0, 0.5, len(top)), strategy="popularity")

    def similar_items(self, item_key: str, k: int = 10) -> list[dict]:
        """Content-based nearest neighbours for a product (by item_key/parent_asin)."""
        iid = self._key_to_id().get(item_key)
        if iid is None or self.content.item_embeddings is None:
            return []
        vec = self.content.item_embeddings[iid]
        _, cand = self.index_content.search(vec, k + 1)
        ids = [int(c) for c in cand[0] if int(c) != iid][:k]
        if not ids:
            return []
        scores = self.content.item_embeddings[np.asarray(ids, dtype=np.int32)] @ vec
        return self._format_output(np.asarray(ids, dtype=np.int32), scores, strategy="content_similar")

    # ---------------------------------------------------------- helper
    def _format_output(
        self,
        item_ids: np.ndarray,
        scores: np.ndarray,
        strategy: str,
    ) -> list[dict]:
        rows = self.items_df.iloc[item_ids].copy()
        rows["rec_score"] = scores
        rows["rec_strategy"] = strategy
        return rows.to_dict("records")

    # ---------------------------------------------------------- convenience
    def recommend_item_ids(
        self,
        user_id: int,
        k: int = 10,
        n_candidates: int = 500,
        diversify: bool = True,
        use_ranker: bool = False,
    ) -> list[int]:
        """Return raw integer item_ids only (for evaluation / offline scoring)."""
        recs = self.recommend(
            user_id, k=k, n_candidates=n_candidates, diversify=diversify, use_ranker=use_ranker
        )
        return [int(r["item_id"]) for r in recs]

    def stats(self) -> dict:
        return {
            "loaded": self.is_loaded(),
            "meta": self.meta,
        }
