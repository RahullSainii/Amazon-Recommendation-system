"""
Content model: TF-IDF over item text -> Truncated SVD -> dense embedding matrix.

The dense (n_items x d) matrix serves two purposes:
  1. Cold-start retrieval for new users (via similarity to a seed item / category).
  2. A `content_similarity` feature in the LightGBM re-ranker.
  3. FAISS index build target for content-based ANN retrieval.

Vectors are L2-normalised so inner product == cosine similarity.
"""
from __future__ import annotations

import logging
import os
import pickle

import numpy as np
import pandas as pd
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer

from .data import ARTIFACT_DIR

logger = logging.getLogger(__name__)

CONTENT_PKL = os.path.join(ARTIFACT_DIR, "content_model.pkl")


class ContentModel:
    """TF-IDF + TruncatedSVD item embedder."""

    def __init__(
        self,
        embed_dim: int = 64,
        max_features: int = 20000,
        ngram_range: tuple = (1, 2),
    ):
        self.embed_dim = embed_dim
        self.vectorizer = TfidfVectorizer(
            stop_words="english",
            max_features=max_features,
            ngram_range=ngram_range,
            sublinear_tf=True,
            min_df=2,
            max_df=0.95,
        )
        self.svd = TruncatedSVD(n_components=embed_dim, random_state=42)
        self.item_embeddings: np.ndarray | None = None  # (n_items, embed_dim)
        self.n_items: int = 0

    # ------------------------------------------------------------ fit
    @staticmethod
    def _build_corpus(items_df: pd.DataFrame) -> list[str]:
        """Concatenate item metadata into a single text field per item."""
        parts = []
        for col in ("title", "brand", "category", "summary", "description"):
            if col in items_df.columns:
                parts.append(items_df[col].fillna("").astype(str))
        if not parts:
            return [""] * len(items_df)
        corpus = parts[0]
        for p in parts[1:]:
            corpus = corpus.str.cat(p, sep=" ")
        return corpus.tolist()

    def fit(self, items_df: pd.DataFrame) -> "ContentModel":
        items_df = items_df.sort_values("item_id").reset_index(drop=True)
        corpus = self._build_corpus(items_df)
        logger.info(
            "Content: fitting TF-IDF on %d items (vocab cap %d)...",
            len(corpus), self.vectorizer.max_features,
        )
        tfidf = self.vectorizer.fit_transform(corpus)
        logger.info("Content: TF-IDF shape %s, reducing to d=%d via SVD",
                    tfidf.shape, self.embed_dim)

        # Truncated SVD gives us dense item embeddings suitable for FAISS.
        embed = self.svd.fit_transform(tfidf).astype(np.float32)

        # L2-normalise so inner product == cosine similarity.
        norms = np.linalg.norm(embed, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        embed = embed / norms

        self.item_embeddings = embed
        self.n_items = embed.shape[0]
        logger.info("Content: embedding matrix %s, explained variance %.3f",
                    embed.shape, float(self.svd.explained_variance_ratio_.sum()))
        return self

    # ------------------------------------------------------------ lookup
    def similarity(self, item_ids_a: np.ndarray, item_ids_b: np.ndarray) -> np.ndarray:
        """Pairwise cosine sim between two lists of item_ids (same length)."""
        a = self.item_embeddings[item_ids_a]
        b = self.item_embeddings[item_ids_b]
        return np.einsum("ij,ij->i", a, b)

    def user_profile(self, item_ids: np.ndarray, weights: np.ndarray | None = None) -> np.ndarray:
        """Content-based user vector = weighted mean of items they've interacted with."""
        if len(item_ids) == 0:
            return np.zeros(self.embed_dim, dtype=np.float32)
        vecs = self.item_embeddings[item_ids]
        if weights is not None:
            w = np.asarray(weights, dtype=np.float32).reshape(-1, 1)
            profile = (vecs * w).sum(axis=0) / max(w.sum(), 1e-8)
        else:
            profile = vecs.mean(axis=0)
        norm = float(np.linalg.norm(profile))
        return (profile / norm).astype(np.float32) if norm > 0 else profile.astype(np.float32)

    # ------------------------------------------------------------ persistence
    def save(self, path: str = CONTENT_PKL) -> None:
        with open(path, "wb") as f:
            pickle.dump({
                "embed_dim": self.embed_dim,
                "vectorizer": self.vectorizer,
                "svd": self.svd,
                "item_embeddings": self.item_embeddings,
                "n_items": self.n_items,
            }, f, protocol=pickle.HIGHEST_PROTOCOL)
        logger.info("Content: saved to %s", path)

    @classmethod
    def load(cls, path: str = CONTENT_PKL) -> "ContentModel":
        with open(path, "rb") as f:
            payload = pickle.load(f)
        m = cls(embed_dim=payload["embed_dim"])
        m.vectorizer = payload["vectorizer"]
        m.svd = payload["svd"]
        m.item_embeddings = payload["item_embeddings"]
        m.n_items = payload["n_items"]
        return m
