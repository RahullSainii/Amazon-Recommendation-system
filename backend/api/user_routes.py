from flask import jsonify, request

from auth import token_required
from database import db
from departments import RULES, mixed_picks, department_ids
from ml_model import rec_system

from . import api_bp
from . import services
from .services import (
    DEFAULT_EXPERIMENT_KEY,
    build_recommendation_explanation,
    log_interaction,
)
from .utils import get_or_create_doc, now_iso, sanitize_string
from .validators import bounded_int_arg, error_response, json_body


@api_bp.route("/preferences", methods=["GET"])
@token_required
def get_preferences():
    prefs = get_or_create_doc(
        "preferences",
        request.user_id,
        {"categories": [], "price_range": "any", "updated_at": now_iso()},
    )
    return jsonify(prefs), 200


@api_bp.route("/preferences", methods=["PUT"])
@token_required
def update_preferences():
    data = json_body()
    payload = {
        "categories": data.get("categories", []) if isinstance(data.get("categories", []), list) else [],
        "price_range": str(data.get("price_range") or "any"),
        "updated_at": now_iso(),
    }
    db.update_one("preferences", {"user_id": request.user_id}, {"$set": payload})
    prefs = get_or_create_doc("preferences", request.user_id, payload)
    return jsonify(prefs), 200


@api_bp.route("/recommendations", methods=["GET"])
@token_required
def get_recommendations():
    limit = bounded_int_arg("limit", 8, 1, 50)
    section = request.args.get("section")
    if section and section not in RULES:
        return error_response("Unknown section")
    assignment = services.get_or_assign_experiment(request.user_id)
    variant = assignment.get("variant_key", "hybrid")
    # Live ALS depends on recent interactions. Cache only the popularity control.
    profile = services.user_profile(request.user_id)
    prefs = db.find_one("preferences", {"user_id": request.user_id}) or {}
    preferred_categories = [str(cat).lower() for cat in prefs.get("categories", []) if cat]
    # Onboarding uses storefront sections, which can span raw catalog categories.
    sections = [section] if section else [key for key in RULES if key in preferred_categories]
    allowed = frozenset().union(*(department_ids(key) for key in sections)) if sections else None
    cached = services.get_cached_recommendations("control", variant, limit) if variant == "popularity" else None
    if variant == "popularity":
        recs = cached or services.get_v2_popularity(limit * 3) or services.get_popularity_recommendations(limit * 3)
        if recs and not cached:
            services.cache_recommendations("control", variant, limit, recs)
    else:
        # Serve the v2 recommender (ALS) using the user's logged interactions as
        # seeds. Fall back to the v1 content model if v2 artefacts are unavailable.
        recs = services.get_v2_recommendations(
            request.user_id, limit * 3, profile=profile, diversify=variant == "diverse",
            allowed_keys=allowed,
        )
        if not recs:
            seed_product_ids = services.get_user_seed_product_ids(request.user_id)
            recs = rec_system.get_user_recommendations(
                request.user_id, limit * 3, seed_product_ids=seed_product_ids
            )

    if (not section and not profile[0] and variant != "popularity" and recs
            and recs[0].get("rec_strategy") == "popularity"):
        recs = mixed_picks(limit, profile[1], preferred_categories)
    elif sections:
        excluded = profile[1] | set(profile[0])
        recs = [rec for rec in recs if rec["product_id"] in allowed and rec["product_id"] not in excluded]
        if len(recs) < limit:
            recs += mixed_picks(limit - len(recs), excluded | {rec["product_id"] for rec in recs}, sections)
    elif preferred_categories:
        filtered = [
            rec for rec in recs
            if any(cat in str(rec.get("category", "")).lower() for cat in preferred_categories)
        ]
        recs = filtered or recs

    recs = [rec for rec in recs if rec.get("product_id") not in profile[1]][:limit]
    for rec in recs:
        rec["experiment_variant"] = variant
        rec["recommendation_explanation"] = build_recommendation_explanation(
            rec,
            user_id=request.user_id,
            preferred_categories=preferred_categories,
        )
    if recs:
        db.insert_one(
            "recommendation_history",
            {
                "user_id": request.user_id,
                "product_ids": [rec.get("product_id") for rec in recs if rec.get("product_id")],
                "experiment_key": DEFAULT_EXPERIMENT_KEY,
                "strategy": recs[0].get("rec_strategy", "unknown"),
                "experiment_variant": variant,
                "explanations": [rec.get("recommendation_explanation") for rec in recs],
                "timestamp": now_iso(),
            },
        )
        services.track_recommendation_impressions(DEFAULT_EXPERIMENT_KEY, variant, recs)

    return jsonify(recs), 200


@api_bp.route("/interactions", methods=["POST"])
@token_required
def record_interaction():
    data = json_body()
    product_id = data.get("product_id")
    if not product_id:
        return error_response("product_id is required")
    action_type = sanitize_string(data.get("type", "view"), 30)
    if action_type not in ("view", "click", "dismiss") or not isinstance(product_id, str):
        return error_response("Invalid interaction")
    log_interaction(request.user_id, product_id, action_type)
    return jsonify({"message": "Interaction logged"}), 201


@api_bp.route("/analytics/summary", methods=["GET"])
@token_required
def analytics_summary():
    days = bounded_int_arg("days", 7, 1, 30)
    assignment = services.get_or_assign_experiment(request.user_id)
    payload = services.get_analytics_summary(days)
    payload["current_experiment"] = {
        "experiment_key": DEFAULT_EXPERIMENT_KEY,
        "variant_key": assignment.get("variant_key", "hybrid"),
    }
    payload["experiment_summary"] = services.get_experiment_summary(DEFAULT_EXPERIMENT_KEY)
    return jsonify(payload), 200


@api_bp.route("/recent", methods=["GET"])
@token_required
def recent_products():
    from catalog import bundled_products
    catalog = bundled_products()
    ids = services.user_profile(request.user_id)[2]
    return jsonify([catalog[pid] for pid in ids if pid in catalog][:10])
