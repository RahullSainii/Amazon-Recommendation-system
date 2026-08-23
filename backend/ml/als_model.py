"""
ALS collaborative-filtering retriever.

Preferred backend: `implicit.als.AlternatingLeastSquares` (Hu, Koren & Volinsky
2008 implicit-feedback ALS). Handles the "rating == confidence" problem
correctly, which is what we actually have here.

Confidence weighting:  c_ui = 1 + alpha * r_ui
  where r_ui = rating for explicit reviews (1..5)
              = 5 * action_weight for merged frontend events (view -> 1, cart -> 3,
                purchase -> 5) already stored in the `weight` column.

Fallback: if `implicit` is unavailable at runtime, fall back to scipy.sparse.linalg.svds
so the pipeline still trains (with degraded but non-broken quality).

Persisted artefacts:
  user_factors : (n_users, k) float32, L2-normalisable for FAISS
  item_factors : (n_items, k) float32
"""
from __future__ import annotations

import logging
import os
import pickle

import numpy as np
import pandas as pd
from scipy.sparse import csr_matrix

from .data import ARTIFACT_DIR

logger = logging.getLogger(__name__)

ALS_PKL = os.path.join(ARTIFACT_DIR, "als_model.pkl")

try:
    from implicit.als import AlternatingLeastSquares
    _HAS_IMPLICIT = True
except Exception as e:  # pragma: no cover
    logger.warning("implicit not importable (%s); will fall back to scipy SVD.", e)
    AlternatingLeastSquares = None
    _HAS_IMPLICIT = False


class ALSRetriever:
    """Wraps implicit-ALS with a stable API."""

    def __init__(
        self,
        factors: int = 64,
        regularization: float = 0.05,
        iterations: int = 20,
        alpha: float = 40.0,
        seed: int = 42,
    ):
        self.factors = factors
        self.regularization = regularization
        self.iterations = iterations
        self.alpha = alpha
        self.seed = seed

        self.user_factors: np.ndarray | None = None  # (n_users, k)
        self.item_factors: np.ndarray | None = None  # (n_items, k)
        self.n_users: int = 0
        self.n_items: int = 0
        self.backend: str = "implicit" if _HAS_IMPLICIT else "scipy-svd"

    # ------------------------------------------------------------ fit
    def fit(
        self,
        train: pd.DataFrame,
        n_users: int,
        n_items: int,
    ) -> "ALSRetriever":
        """
        train columns: user_id (int), item_id (int), weight (float)
        n_users / n_items: full ID space dimensions (may exceed max seen in train).
        """
        self.n_users = int(n_users)
        self.n_items = int(n_items)

        rows = train["user_id"].to_numpy(dtype=np.int32)
        cols = train["item_id"].to_numpy(dtype=np.int32)
        weights = train["weight"].to_numpy(dtype=np.float32)
        # r_ui as "confidence-scaling rating": clip to [0, 5]
        weights = np.clip(weights, 0.0, 5.0)

        # Confidence: c_ui = 1 + alpha * r_ui  (Hu/Koren/Volinsky 2008)
        # implicit expects the user-item matrix; it applies confidence internally
        # when passed the raw counts. We pass raw rating-as-count and let
        # `alpha` in the AlternatingLeastSquares constructor handle scaling.
        # For scipy fallback we apply it manually.

        if _HAS_IMPLICIT:
            ui = csr_matrix((weights, (rows, cols)), shape=(n_users, n_items))
            model = AlternatingLeastSquares(
                factors=self.factors,
                regularization=self.regularization,
                iterations=self.iterations,
                alpha=self.alpha,
                random_state=self.seed,
                use_gpu=False,
                calculate_training_loss=False,
            )
            logger.info(
                "ALS: fitting (implicit) factors=%d iters=%d alpha=%.1f "
                "reg=%.3f users=%d items=%d nnz=%d",
                self.factors, self.iterations, self.alpha,
                self.regularization, n_users, n_items, ui.nnz,
            )
            model.fit(ui, show_progress=False)
            self.user_factors = np.asarray(model.user_factors, dtype=np.float32)
            self.item_factors = np.asarray(model.item_factors, dtype=np.float32)
        else:
            confidence = 1.0 + self.alpha * weights
            ui = csr_matrix((confidence, (rows, cols)), shape=(n_users, n_items))
            from scipy.sparse.linalg import svds
            k = min(self.factors, min(n_users, n_items) - 1)
            logger.info("ALS (SVD-fallback): svds k=%d nnz=%d", k, ui.nnz)
            U, s, Vt = svds(ui.astype(float), k=k)
            self.user_factors = (U * s).astype(np.float32)
            self.item_factors = Vt.T.astype(np.float32)

        logger.info(
            "ALS: user_factors %s  item_factors %s  (backend=%s)",
            self.user_factors.shape, self.item_factors.shape, self.backend,
        )
        return self

    # ------------------------------------------------------------ scoring
    def user_vector(self, user_id: int) -> np.ndarray | None:
        if self.user_factors is None or not (0 <= user_id < self.n_users):
            return None
        return self.user_factors[user_id]

    def score(self, user_id: int, item_ids: np.ndarray) -> np.ndarray | None:
        """Dot-product scores for a user against a subset of items."""
        u = self.user_vector(user_id)
        if u is None:
            return None
        return self.item_factors[item_ids] @ u

    # ------------------------------------------------------------ persistence
    def save(self, path: str = ALS_PKL) -> None:
        with open(path, "wb") as f:
            pickle.dump({
                "factors": self.factors,
                "regularization": self.regularization,
                "iterations": self.iterations,
                "alpha": self.alpha,
                "seed": self.seed,
                "user_factors": self.user_factors,
                "item_factors": self.item_factors,
                "n_users": self.n_users,
                "n_items": self.n_items,
                "backend": self.backend,
            }, f, protocol=pickle.HIGHEST_PROTOCOL)
        logger.info("ALS: saved to %s", path)

    @classmethod
    def load(cls, path: str = ALS_PKL) -> "ALSRetriever":
        with open(path, "rb") as f:
            p = pickle.load(f)
        m = cls(
            factors=p["factors"],
            regularization=p["regularization"],
            iterations=p["iterations"],
            alpha=p["alpha"],
            seed=p["seed"],
        )
        m.user_factors = p["user_factors"]
        m.item_factors = p["item_factors"]
        m.n_users = p["n_users"]
        m.n_items = p["n_items"]
        m.backend = p["backend"]
        return m
