"""
FAISS ANN wrapper for item embeddings.

For 8K items on a laptop, `IndexFlatIP` is already sub-millisecond, so we don't
need IVFPQ.  We expose the API so the pipeline can be scaled to 1M+ items
without code changes: swap `_build_index` to `IndexIVFPQ` under a size threshold.

Fallback: if FAISS is unavailable, use a numpy top-k over the raw matrix.
"""
from __future__ import annotations

import logging
import os
import pickle

import numpy as np

from .data import ARTIFACT_DIR

logger = logging.getLogger(__name__)

INDEX_PKL = os.path.join(ARTIFACT_DIR, "faiss_index.pkl")

try:
    import faiss  # type: ignore
    _HAS_FAISS = True
except Exception as e:  # pragma: no cover
    logger.warning("FAISS not importable (%s); falling back to numpy top-k.", e)
    faiss = None
    _HAS_FAISS = False


class ItemIndex:
    """Approximate top-K retrieval over item vectors (inner product)."""

    def __init__(self, vectors: np.ndarray | None = None):
        self.dim: int = int(vectors.shape[1]) if vectors is not None else 0
        self.n_items: int = int(vectors.shape[0]) if vectors is not None else 0
        self.vectors: np.ndarray | None = None
        self._index = None
        self.backend: str = "faiss" if _HAS_FAISS else "numpy"
        if vectors is not None:
            self.build(vectors)

    def build(self, vectors: np.ndarray) -> "ItemIndex":
        vectors = np.ascontiguousarray(vectors.astype(np.float32))
        self.vectors = vectors
        self.dim = vectors.shape[1]
        self.n_items = vectors.shape[0]

        if _HAS_FAISS:
            self._index = faiss.IndexFlatIP(self.dim)
            self._index.add(vectors)
            logger.info("Index: FAISS IndexFlatIP built  (n=%d, d=%d)", self.n_items, self.dim)
        else:
            self._index = None
            logger.info("Index: numpy fallback  (n=%d, d=%d)", self.n_items, self.dim)
        return self

    def search(
        self,
        query: np.ndarray,
        k: int = 200,
    ) -> tuple[np.ndarray, np.ndarray]:
        """
        query: (d,) single vector or (m, d) batch
        Returns (scores, item_ids), both shape (m, k).
        """
        if query.ndim == 1:
            query = query.reshape(1, -1)
        query = np.ascontiguousarray(query.astype(np.float32))
        k = min(k, self.n_items)

        if _HAS_FAISS and self._index is not None:
            scores, ids = self._index.search(query, k)
            return scores, ids

        # numpy fallback: dot product then argpartition
        sim = query @ self.vectors.T  # (m, n_items)
        idx = np.argpartition(-sim, kth=k - 1, axis=1)[:, :k]
        sorted_within = np.take_along_axis(
            idx, np.argsort(-np.take_along_axis(sim, idx, axis=1), axis=1), axis=1
        )
        scores = np.take_along_axis(sim, sorted_within, axis=1)
        return scores, sorted_within

    def save(self, path: str = INDEX_PKL) -> None:
        with open(path, "wb") as f:
            pickle.dump({
                "dim": self.dim,
                "n_items": self.n_items,
                "vectors": self.vectors,
                "backend": self.backend,
            }, f, protocol=pickle.HIGHEST_PROTOCOL)
        logger.info("Index: saved to %s", path)

    @classmethod
    def load(cls, path: str = INDEX_PKL) -> "ItemIndex":
        with open(path, "rb") as f:
            p = pickle.load(f)
        m = cls()
        m.build(p["vectors"])
        return m
