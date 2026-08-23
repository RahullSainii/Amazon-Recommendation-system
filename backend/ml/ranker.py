"""
LightGBM LambdaRank re-ranker.

Feature vector per (user, candidate_item):

    als_score          : ALS dot product (user_factor . item_factor)
    content_sim        : cosine(user_content_profile, item_content_embed)
    popularity         : log1p(item interaction count in train)
    pop_rank_norm      : 1 - popularity_rank / n_items   (in [0, 1])
    item_mean_rating   : average explicit rating for the item
    price              : parsed float, NaN filled with median
    log_price          : log1p(price)
    price_missing      : 1 if price was NaN
    user_history_len   : log1p(count of train interactions for the user)
    user_avg_rating    : average rating the user has given so far
    category_match     : 1 if item.category in top-3 categories from user history
    fresh_days         : days between item's median ts and split_ts (freshness)

Training data construction
--------------------------
Positives = train interactions.
Negatives = for each positive, sample `n_neg` random items the user has NOT
            interacted with in train.
Query group = user_id (LambdaRank ranks *within* each user's candidate list).
"""
from __future__ import annotations

import logging
import os
import pickle
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .als_model import ALSRetriever
from .content_model import ContentModel
from .data import ARTIFACT_DIR

logger = logging.getLogger(__name__)

RANKER_PKL = os.path.join(ARTIFACT_DIR, "ranker.pkl")

try:
    import lightgbm as lgb
    _HAS_LGB = True
except Exception as e:  # pragma: no cover
    logger.warning("lightgbm not importable (%s); ranker disabled.", e)
    lgb = None
    _HAS_LGB = False


FEATURE_COLS = [
    "als_score",
    "content_sim",
    "popularity",
    "pop_rank_norm",
    "item_mean_rating",
    "price",
    "log_price",
    "price_missing",
    "user_history_len",
    "user_avg_rating",
    "category_match",
    "fresh_days",
]


@dataclass
class FeatureStore:
    """Precomputed per-item and per-user features used by the ranker."""
    # per item (indexed by item_id)
    popularity: np.ndarray                 # (n_items,) log1p(count)
    pop_rank_norm: np.ndarray              # (n_items,) in [0,1]
    item_mean_rating: np.ndarray           # (n_items,)
    item_price: np.ndarray                 # (n_items,)  price filled
    item_price_missing: np.ndarray         # (n_items,) uint8
    item_log_price: np.ndarray             # (n_items,)
    item_fresh_days: np.ndarray            # (n_items,)
    item_category: np.ndarray              # (n_items,) obj -> str

    # per user
    user_history: dict[int, np.ndarray]    # user_id -> item_ids seen in train
    user_avg_rating: dict[int, float]      # user_id -> mean rating
    user_top_categories: dict[int, set]    # user_id -> {top-3 category strings}
    user_content_profile: dict[int, np.ndarray]  # user_id -> content embedding

    price_median: float
    split_ts: int

    @classmethod
    def build(
        cls,
        train: pd.DataFrame,
        items: pd.DataFrame,
        content: ContentModel,
        split_ts: int,
    ) -> "FeatureStore":
        n_items = len(items)

        # ---- item side
        counts = train.groupby("item_id").size()
        popularity = np.zeros(n_items, dtype=np.float32)
        popularity[counts.index.to_numpy()] = np.log1p(counts.to_numpy())

        # pop rank normalised
        rank_order = np.argsort(-popularity)  # highest pop first
        pop_rank_norm = np.empty(n_items, dtype=np.float32)
        pop_rank_norm[rank_order] = 1.0 - np.arange(n_items) / max(n_items - 1, 1)

        mean_rating = train.groupby("item_id")["weight"].mean()
        item_mean_rating = np.full(n_items, np.nan, dtype=np.float32)
        item_mean_rating[mean_rating.index.to_numpy()] = mean_rating.to_numpy()
        item_mean_rating = np.nan_to_num(item_mean_rating, nan=float(np.nanmean(item_mean_rating) if np.isfinite(np.nanmean(item_mean_rating)) else 3.0))

        price_raw = items.sort_values("item_id")["price"].to_numpy(dtype=np.float64)
        price_missing = np.isnan(price_raw).astype(np.uint8)
        price_median = float(np.nanmedian(price_raw)) if np.isfinite(np.nanmedian(price_raw)) else 0.0
        item_price = np.where(price_missing == 1, price_median, price_raw).astype(np.float32)
        item_log_price = np.log1p(np.clip(item_price, 0, None)).astype(np.float32)

        item_ts_med = train.groupby("item_id")["ts"].median()
        item_ts = np.full(n_items, split_ts, dtype=np.int64)
        item_ts[item_ts_med.index.to_numpy()] = item_ts_med.to_numpy().astype(np.int64)
        item_fresh_days = ((split_ts - item_ts) / 86400.0).astype(np.float32)

        item_category = items.sort_values("item_id")["category"].fillna("").astype(str).to_numpy()

        # ---- user side
        user_history: dict[int, np.ndarray] = {}
        user_avg_rating: dict[int, float] = {}
        user_top_categories: dict[int, set] = {}
        user_content_profile: dict[int, np.ndarray] = {}

        logger.info("FeatureStore: aggregating per-user features...")
        for uid, group in train.groupby("user_id"):
            items_seen = group["item_id"].to_numpy(dtype=np.int32)
            weights = group["weight"].to_numpy(dtype=np.float32)
            user_history[int(uid)] = items_seen
            user_avg_rating[int(uid)] = float(weights.mean())

            cats = item_category[items_seen]
            if cats.size > 0:
                # top-3 categories by count
                unique, counts_c = np.unique(cats, return_counts=True)
                order = np.argsort(-counts_c)[:3]
                user_top_categories[int(uid)] = set(unique[order].tolist())
            else:
                user_top_categories[int(uid)] = set()

            user_content_profile[int(uid)] = content.user_profile(items_seen, weights)

        return cls(
            popularity=popularity,
            pop_rank_norm=pop_rank_norm,
            item_mean_rating=item_mean_rating,
            item_price=item_price,
            item_price_missing=price_missing,
            item_log_price=item_log_price,
            item_fresh_days=item_fresh_days,
            item_category=item_category,
            user_history=user_history,
            user_avg_rating=user_avg_rating,
            user_top_categories=user_top_categories,
            user_content_profile=user_content_profile,
            price_median=price_median,
            split_ts=split_ts,
        )

    # ---------------------------------------------------------- feature build
    def make_features(
        self,
        user_id: int,
        item_ids: np.ndarray,
        als: ALSRetriever,
        content: ContentModel,
    ) -> np.ndarray:
        """Return (len(item_ids), len(FEATURE_COLS)) float32 matrix."""
        n = len(item_ids)
        F = np.zeros((n, len(FEATURE_COLS)), dtype=np.float32)

        # ALS score
        als_scores = als.score(user_id, item_ids)
        if als_scores is None:
            als_scores = np.zeros(n, dtype=np.float32)
        F[:, 0] = als_scores

        # Content similarity to user profile
        prof = self.user_content_profile.get(int(user_id))
        if prof is None or np.all(prof == 0):
            F[:, 1] = 0.0
        else:
            F[:, 1] = content.item_embeddings[item_ids] @ prof

        F[:, 2] = self.popularity[item_ids]
        F[:, 3] = self.pop_rank_norm[item_ids]
        F[:, 4] = self.item_mean_rating[item_ids]
        F[:, 5] = self.item_price[item_ids]
        F[:, 6] = self.item_log_price[item_ids]
        F[:, 7] = self.item_price_missing[item_ids]

        history = self.user_history.get(int(user_id), np.empty(0, dtype=np.int32))
        F[:, 8] = float(np.log1p(len(history)))
        F[:, 9] = float(self.user_avg_rating.get(int(user_id), 0.0))

        top_cats = self.user_top_categories.get(int(user_id), set())
        if top_cats:
            F[:, 10] = np.fromiter(
                (1.0 if self.item_category[i] in top_cats else 0.0 for i in item_ids),
                dtype=np.float32,
                count=n,
            )

        F[:, 11] = self.item_fresh_days[item_ids]

        # sanitise
        np.nan_to_num(F, copy=False, nan=0.0, posinf=1e6, neginf=-1e6)
        return F


class Ranker:
    """LightGBM LambdaRank wrapper."""

    def __init__(
        self,
        n_negatives: int = 8,
        num_leaves: int = 63,
        learning_rate: float = 0.05,
        n_estimators: int = 300,
        seed: int = 42,
    ):
        self.n_negatives = n_negatives
        self.num_leaves = num_leaves
        self.learning_rate = learning_rate
        self.n_estimators = n_estimators
        self.seed = seed
        self.model = None
        self.enabled = _HAS_LGB

    # ---------------------------------------------------------- training data
    def _build_training_data(
        self,
        train: pd.DataFrame,
        n_items: int,
        store: FeatureStore,
        als: ALSRetriever,
        content: ContentModel,
        hard_neg_pool: int = 300,
        hard_neg_ratio: float = 0.75,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """
        Negatives are drawn from ALS's own top-N retrieval candidates
        (`hard_neg_ratio` of them) and uniform random (`1 - hard_neg_ratio`).

        This addresses the classic two-stage train/serve mismatch: the ranker
        is deployed on hard negatives (items ALS already thinks are plausible),
        so it must learn to discriminate them from positives -- not from
        random junk items.
        """
        rng = np.random.default_rng(self.seed)

        # Pre-compute a full items-per-user ALS top-N once
        logger.info(
            "Ranker: pre-computing ALS top-%d for hard-negative sampling...",
            hard_neg_pool,
        )
        # (n_users, k)  x  (n_items, k)^T  ->  (n_users, n_items)  (chunked)
        user_ids_all = train["user_id"].unique()
        top_by_user: dict[int, np.ndarray] = {}
        chunk = 512
        for start in range(0, len(user_ids_all), chunk):
            uids = user_ids_all[start:start + chunk]
            uvec = als.user_factors[uids]
            scores = uvec @ als.item_factors.T  # (chunk, n_items)
            top = np.argpartition(-scores, kth=hard_neg_pool - 1, axis=1)[:, :hard_neg_pool]
            for i, uid in enumerate(uids):
                top_by_user[int(uid)] = top[i].astype(np.int32)

        X_blocks: list[np.ndarray] = []
        y_blocks: list[np.ndarray] = []
        group_sizes: list[int] = []

        logger.info(
            "Ranker: building training set (users=%d, neg/pos=%d, hard=%.0f%%)...",
            train["user_id"].nunique(), self.n_negatives, hard_neg_ratio * 100,
        )

        for uid, group in train.groupby("user_id"):
            pos = group["item_id"].to_numpy(dtype=np.int32)
            pos_ratings = group["weight"].to_numpy(dtype=np.float32)
            if pos.size == 0:
                continue

            n_neg = self.n_negatives * pos.size
            n_hard = int(n_neg * hard_neg_ratio)
            n_rand = n_neg - n_hard

            pool = top_by_user.get(int(uid))
            if pool is None:
                hard = np.empty(0, dtype=np.int32)
            else:
                hard_all = np.setdiff1d(pool, pos, assume_unique=False)
                if hard_all.size == 0:
                    hard = np.empty(0, dtype=np.int32)
                else:
                    hard = rng.choice(hard_all, size=min(n_hard, hard_all.size), replace=False)

            rand = rng.integers(0, n_items, size=n_rand * 2, dtype=np.int32)
            rand = np.setdiff1d(rand, pos, assume_unique=False)[:n_rand]
            neg = np.concatenate([hard, rand])
            if neg.size == 0:
                continue

            cand = np.concatenate([pos, neg])
            # Graded LambdaRank labels: 5-star -> 4, 4-star -> 3, 3-star -> 2,
            # 1-2 star -> 1, unobserved (negative) -> 0.  LambdaRank optimises
            # NDCG which uses 2^label - 1 gains, so graded labels give the tree
            # ensemble a much richer signal than binary 0/1.
            grade = np.clip(np.round(pos_ratings).astype(np.int32) - 1, 0, 4)
            labels = np.concatenate([
                grade,
                np.zeros(neg.size, dtype=np.int32),
            ])
            feats = store.make_features(int(uid), cand, als, content)

            X_blocks.append(feats)
            y_blocks.append(labels)
            group_sizes.append(cand.size)

        X = np.vstack(X_blocks) if X_blocks else np.zeros((0, len(FEATURE_COLS)), dtype=np.float32)
        y = np.concatenate(y_blocks) if y_blocks else np.zeros(0, dtype=np.int32)
        groups = np.asarray(group_sizes, dtype=np.int32)
        logger.info("Ranker: training tensor X=%s y=%s n_queries=%d",
                    X.shape, y.shape, groups.size)
        return X, y, groups

    # ---------------------------------------------------------- fit
    def fit(
        self,
        train: pd.DataFrame,
        n_items: int,
        store: FeatureStore,
        als: ALSRetriever,
        content: ContentModel,
    ) -> "Ranker":
        if not self.enabled:
            logger.warning("Ranker: lightgbm not available; skipping fit.")
            return self

        X, y, groups = self._build_training_data(train, n_items, store, als, content)
        if X.shape[0] == 0:
            logger.warning("Ranker: empty training tensor; skipping fit.")
            self.model = None
            return self

        self.model = lgb.LGBMRanker(
            objective="lambdarank",
            num_leaves=self.num_leaves,
            learning_rate=self.learning_rate,
            n_estimators=self.n_estimators,
            random_state=self.seed,
            min_child_samples=20,
            verbose=-1,
        )
        self.model.fit(X, y, group=groups)
        logger.info("Ranker: LightGBM LambdaRank trained (n_trees=%d).", self.model.n_estimators_)
        return self

    # ---------------------------------------------------------- predict
    def score(
        self,
        user_id: int,
        item_ids: np.ndarray,
        store: FeatureStore,
        als: ALSRetriever,
        content: ContentModel,
    ) -> np.ndarray:
        feats = store.make_features(user_id, item_ids, als, content)
        if self.model is None:
            # graceful degradation: fall back to ALS + popularity blend
            return 0.7 * feats[:, 0] + 0.3 * feats[:, 3]
        return self.model.predict(feats)

    # ---------------------------------------------------------- persistence
    def save(self, path: str = RANKER_PKL) -> None:
        payload = {
            "n_negatives": self.n_negatives,
            "num_leaves": self.num_leaves,
            "learning_rate": self.learning_rate,
            "n_estimators": self.n_estimators,
            "seed": self.seed,
            "model": self.model,
            "enabled": self.enabled,
        }
        with open(path, "wb") as f:
            pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
        logger.info("Ranker: saved to %s", path)

    @classmethod
    def load(cls, path: str = RANKER_PKL) -> "Ranker":
        with open(path, "rb") as f:
            p = pickle.load(f)
        m = cls(
            n_negatives=p["n_negatives"],
            num_leaves=p["num_leaves"],
            learning_rate=p["learning_rate"],
            n_estimators=p["n_estimators"],
            seed=p["seed"],
        )
        m.model = p["model"]
        m.enabled = p["enabled"]
        return m
