"""One lazy inference instance per worker, shared by HTTP and dashboard requests."""
import json
import threading
from pathlib import Path
import logging
import os

logger = logging.getLogger(__name__)

_recommender = None
_load_error: str | None = None
_attempted = False


SERVING = Path(__file__).resolve().parents[1] / "serving"
_lock = threading.Lock()


def load_serving():
    """Rebuild both search indexes from trained float32 vectors."""
    import numpy as np
    import pandas as pd
    from .pipeline import RecommenderV2, ALSRetriever, ContentModel, ItemIndex

    model = RecommenderV2()
    report = json.loads((SERVING / "evaluation.json").read_text())
    model.meta = dict(report["pipeline_meta"], ranker_enabled=False, serving_mode="als")
    stats = model.meta["dataset_stats"]
    count = stats["n_items"]
    model.als = ALSRetriever(factors=model.meta["als_factors"])
    model.als.backend = model.meta["als_backend"]
    model.als.n_users = stats["n_users"]
    model.als.n_items = count
    model.als.user_factors = np.load(SERVING / "factors.npy", mmap_mode="r", allow_pickle=False)
    model.content = ContentModel(embed_dim=model.meta["content_dim"])
    model.content.n_items = count
    with np.load(SERVING / "items.npz", allow_pickle=False) as data:
        keys = data["keys"]
        model.als.item_factors = data["factors"]
        model.content.item_embeddings = data["embeddings"]
        model._popularity_order = np.argsort(-data["popularity"]).astype(np.int32)
    if (len(set(keys)) != count or len(keys) != count or len(model._popularity_order) != count
            or model.als.item_factors.shape != (count, model.meta["als_factors"])
            or model.als.user_factors.shape != (stats["n_users"], model.meta["als_factors"])
            or model.content.item_embeddings.shape != (count, model.content.embed_dim)):
        raise ValueError("Invalid serving model dimensions")
    model.items_df = pd.DataFrame({"item_id": np.arange(count), "item_key": keys})
    model.dataset = {"items": model.items_df, "stats": stats}
    model.index_als = ItemIndex(model.als.item_factors)
    model.index_content = ItemIndex(model.content.item_embeddings)
    return model


def get_recommender():
    with _lock:
        return _load_once()


def _load_once():
    """Return a loaded RecommenderV2, or None if unavailable (or in tests)."""
    global _recommender, _load_error, _attempted

    if os.getenv("APP_ENV") == "test":
        return None
    if _recommender is not None:
        return _recommender
    if _attempted and _recommender is None:
        # Don't retry a known-failed load on every request.
        return None

    _attempted = True
    try:
        if (SERVING / "items.npz").exists():
            _recommender = load_serving()
        else:
            from .pipeline import RecommenderV2
            _recommender = RecommenderV2().load()
        _load_error = None
        logger.info("v2 recommender loaded (ALS backend=%s)", _recommender.als.backend)
    except FileNotFoundError as exc:
        _load_error = f"artefacts missing: {exc}"
        logger.warning("v2 load failed: %s", _load_error)
    except Exception as exc:  # pragma: no cover
        _load_error = f"{type(exc).__name__}: {exc}"
        logger.warning("v2 load failed: %s", _load_error)
    return _recommender


def load_error() -> str | None:
    return _load_error
