"""
Process-wide cached loader for the v2 recommender.

Both the API routes and the recommendation services share this single loaded
instance so the ~200 MB of artefacts are held once per process. Loading is lazy
(first request) and never happens under the test environment.
"""

import logging
import os

logger = logging.getLogger(__name__)

_recommender = None
_load_error: str | None = None
_attempted = False


def get_recommender():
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
        from .pipeline import RecommenderV2  # heavy import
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
