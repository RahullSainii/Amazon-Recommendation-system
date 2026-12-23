import logging
import json
from pathlib import Path
import time

from flask import jsonify, request

from config import Config
from ml_model import rec_system

from . import api_bp
from .validators import bounded_int_arg
from ml.service import SERVING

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
    return jsonify(_metrics(_get_v2()))


def _metrics(model):
    if model and model.meta.get("serving_mode") == "als":
        report = json.loads((SERVING / "evaluation.json").read_text())
        metrics = report["models"]["hybrid_als"]
        return dict(model_type="ALS (offline evaluation)", n_users=model.als.n_users,
                       n_items=model.content.n_items,
                       n_interactions=model.meta["dataset_stats"]["n_interactions"],
                       precision_at_10=metrics["precision@10"]["mean"],
                       ndcg_at_10=metrics["ndcg@10"]["mean"],
                       catalog_coverage=metrics["coverage@10"])
    return rec_system.get_metrics()


@api_bp.route("/ml/health", methods=["GET"])
def ml_health():
    has_model = rec_system.df is not None
    if not Config.LOAD_ML_ON_STARTUP:
        status = "skipped"
    else:
        status = "healthy" if has_model else "degraded"
    v2 = _get_v2()
    return jsonify({
        "status": "healthy" if v2 else status,
        "model_loaded": v2 is not None or has_model,
        "collaborative_filtering": v2 is not None or rec_system.user_factors is not None,
        "content_based": v2 is not None or rec_system.tfidf_matrix is not None,
        "n_products": v2.content.n_items if v2 else (len(rec_system.df) if has_model else 0),
        "eval_metrics": _metrics(v2),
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
    path = SERVING / "evaluation.json"
    if not path.exists():
        from ml.evaluate import EVAL_JSON
        path = Path(EVAL_JSON)
    if not path.exists():
        return jsonify({"error": "no eval report yet; run python -m ml.evaluate"}), 404
    with open(path, "r", encoding="utf-8") as f:
        return jsonify(json.load(f)), 200


@api_bp.route("/ml/v2/recommend/<int:user_id>", methods=["GET"])
def ml_v2_recommend(user_id: int):
    v2 = _get_v2()
    if v2 is None:
        return jsonify({"error": "v2 unavailable", "details": _v2_error_value()}), 503

    k = bounded_int_arg("k", 10, 1, 50)
    diversify = request.args.get("diversify", "true").lower() != "false"
    n_candidates = bounded_int_arg("n_candidates", 200, k, 2000)

    t0 = time.perf_counter()
    recs = v2.recommend(user_id, k=k, n_candidates=n_candidates, diversify=diversify)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    if v2.meta.get("serving_mode") == "als":
        from catalog import bundled_products
        from .utils import parse_price
        catalog = bundled_products()
        for rec in recs:
            product = catalog[rec["item_key"]]
            rec.update(title=product["product_name"], category=product.get("category", ""),
                       price=parse_price(product.get("discounted_price")) or None)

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
