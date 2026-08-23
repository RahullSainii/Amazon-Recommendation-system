import logging
import os
import time

from flask import jsonify, request

from config import Config
from ml_model import rec_system

from . import api_bp

logger = logging.getLogger(__name__)

# ------------------------------------------------------------ v2 pipeline
# Shared, process-wide cached loader (see ml/service.py) so the artefacts are
# held once and shared with the recommendation services.
from ml.service import get_recommender as _get_v2, load_error as _v2_load_error


def _v2_error_value():
    return _v2_load_error()


# ------------------------------------------------------------ v1 (legacy) endpoints
@api_bp.route("/ml/metrics", methods=["GET"])
def get_ml_metrics():
    return jsonify(rec_system.get_metrics()), 200


@api_bp.route("/ml/health", methods=["GET"])
def ml_health():
    has_model = rec_system.df is not None
    if not Config.LOAD_ML_ON_STARTUP:
        status = "skipped"
    else:
        status = "healthy" if has_model else "degraded"
    v2 = _get_v2()
    return jsonify({
        "status": status,
        "model_loaded": has_model,
        "collaborative_filtering": rec_system.user_factors is not None,
        "content_based": rec_system.tfidf_matrix is not None,
        "n_products": len(rec_system.df) if has_model else 0,
        "eval_metrics": rec_system.get_metrics(),
        "ml_startup_enabled": Config.LOAD_ML_ON_STARTUP,
        "v2": {
            "loaded": v2 is not None,
            "error": _v2_error_value(),
            "meta": (v2.meta if v2 is not None else None),
        },
    }), 200


# ------------------------------------------------------------ v2 endpoints
@api_bp.route("/ml/v2/health", methods=["GET"])
def ml_v2_health():
    v2 = _get_v2()
    if v2 is None:
        return jsonify({"status": "unavailable", "error": _v2_error_value()}), 503
    return jsonify({
        "status": "healthy",
        "meta": v2.meta,
        "als_backend": v2.als.backend,
        "index_backend_als": v2.index_als.backend,
        "content_dim": v2.content.embed_dim,
        "n_items": v2.content.n_items,
        "n_users": v2.als.n_users,
    }), 200


@api_bp.route("/ml/v2/metrics", methods=["GET"])
def ml_v2_metrics():
    """Return the latest offline evaluation report if one exists."""
    from ml.evaluate import EVAL_JSON
    if not os.path.exists(EVAL_JSON):
        return jsonify({"error": "no eval report yet; run python -m ml.evaluate"}), 404
    import json
    with open(EVAL_JSON, "r", encoding="utf-8") as f:
        return jsonify(json.load(f)), 200


@api_bp.route("/ml/v2/recommend/<int:user_id>", methods=["GET"])
def ml_v2_recommend(user_id: int):
    v2 = _get_v2()
    if v2 is None:
        return jsonify({"error": "v2 unavailable", "details": _v2_error_value()}), 503

    k = int(request.args.get("k", 10))
    diversify = request.args.get("diversify", "true").lower() != "false"
    n_candidates = int(request.args.get("n_candidates", 200))

    t0 = time.perf_counter()
    recs = v2.recommend(user_id, k=k, n_candidates=n_candidates, diversify=diversify)
    dt_ms = (time.perf_counter() - t0) * 1000.0

    return jsonify({
        "user_id": user_id,
        "k": k,
        "diversify": diversify,
        "latency_ms": round(dt_ms, 2),
        "strategy": recs[0].get("rec_strategy") if recs else "empty",
        "results": [
            {
                "item_id": int(r["item_id"]),
                "item_key": r["item_key"],
                "title": r.get("title", ""),
                "brand": r.get("brand", ""),
                "category": r.get("category", ""),
                "price": None if r.get("price") is None or (
                    isinstance(r.get("price"), float) and (r["price"] != r["price"])
                ) else float(r["price"]),
                "score": float(r["rec_score"]),
            }
            for r in recs
        ],
    }), 200
