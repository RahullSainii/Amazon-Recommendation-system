import os
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

from catalog import bundled_products
from database import db
from monitoring import INFERENCE, EVENTS, COVERAGE
from ml_model import rec_system
from redis_client import cache_get_json, cache_set_json, increment_counter, redis_client

from .utils import get_or_create_doc, hydrate_cart_items, now_iso, sanitize_string


EXPERIMENT_ENABLED = os.getenv("ENABLE_RECOMMENDATION_AB_TEST", "false").lower() == "true"
DEFAULT_EXPERIMENT_KEY = "recommendation_strategy_v2" if EXPERIMENT_ENABLED else "personalized_v2"
DEFAULT_EXPERIMENT_VARIANTS = ("hybrid", "popularity", "diverse")


def initialize_user_state(user_id):
    db.insert_one(
        "preferences",
        {"user_id": user_id, "categories": [], "price_range": "any", "updated_at": now_iso()},
    )
    db.insert_one("carts", {"user_id": user_id, "items": [], "updated_at": now_iso()})
    db.insert_one("wishlists", {"user_id": user_id, "product_ids": [], "updated_at": now_iso()})


def build_cart_response(user_id):
    cart = get_or_create_doc("carts", user_id, {"items": [], "updated_at": now_iso()})
    hydrated, subtotal = hydrate_cart_items(cart.get("items", []))
    return {
        "items": hydrated,
        "subtotal": round(subtotal, 2),
        "count": sum(item.get("quantity", 1) for item in cart.get("items", [])),
    }


def log_interaction(user_id, product_id, action_type):
    timestamp = now_iso()
    db.insert_one(
        "interactions",
        {
            "user_id": user_id,
            "product_id": product_id,
            "action_type": sanitize_string(action_type, 30),
            "timestamp": timestamp,
        },
    )
    _increment_event_counters(sanitize_string(action_type, 30), timestamp)
    if action_type in ("click", "purchase", "add_to_cart", "dismiss"):
        history = db.find("recommendation_history", {"user_id": user_id})
        cutoff = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        for entry in reversed(history):
            if entry.get("timestamp", "") < cutoff:
                break
            if product_id in entry.get("product_ids", []) and entry.get("experiment_key") == DEFAULT_EXPERIMENT_KEY:
                track_experiment_event(DEFAULT_EXPERIMENT_KEY, entry["experiment_variant"], action_type)
                break


def create_order(user_id, address, payment_method):
    cart = get_or_create_doc("carts", user_id, {"items": [], "updated_at": now_iso()})
    hydrated, subtotal = hydrate_cart_items(cart.get("items", []))
    if not hydrated:
        return None

    order = {
        "order_id": str(uuid.uuid4()),
        "user_id": user_id,
        "items": hydrated,
        "subtotal": round(subtotal, 2),
        "address": sanitize_string(address, 1000),
        "payment_method": sanitize_string(payment_method, 50),
        "status": "confirmed",
        "created_at": now_iso(),
    }
    db.insert_one("orders", order)
    db.update_one("carts", {"user_id": user_id}, {"$set": {"items": [], "updated_at": now_iso()}})

    for item in hydrated:
        log_interaction(user_id, item.get("product_id"), "purchase")

    return order


def _stable_bucket(value):
    digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


def get_or_assign_experiment(user_id, experiment_key=DEFAULT_EXPERIMENT_KEY):
    if not EXPERIMENT_ENABLED:
        return {"experiment_key": experiment_key, "variant_key": "hybrid"}
    existing = db.find_one("user_experiment_assignments", {"user_id": user_id, "experiment_key": experiment_key})
    if existing:
        return existing

    bucket = _stable_bucket(f"{experiment_key}:{user_id}") % len(DEFAULT_EXPERIMENT_VARIANTS)
    variant = DEFAULT_EXPERIMENT_VARIANTS[bucket]
    assignment = {
        "assignment_id": str(uuid.uuid4()),
        "user_id": user_id,
        "experiment_key": experiment_key,
        "variant_key": variant,
        "assigned_at": now_iso(),
    }
    db.insert_one("user_experiment_assignments", assignment)
    return assignment


def activity_profile(events, now=None, limit=20):
    """Half-life of seven days, with a boost for the last 30 minutes."""
    now = now or datetime.now(timezone.utc)
    strength = {"purchase": 6, "add_to_cart": 4, "click": 2, "view": 1}
    scores, hidden, recent = {}, set(), []
    for event in sorted(events, key=lambda e: e.get("timestamp") or "", reverse=True):
        pid, action = event.get("product_id"), event.get("action_type")
        if not pid:
            continue
        if action == "dismiss":
            hidden.add(pid)
            continue
        if action not in strength:
            continue
        try:
            when = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
            age = max(0, (now - when.astimezone(timezone.utc)).total_seconds())
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if action == "view" and pid not in recent and len(recent) < 30:
            recent.append(pid)
        # Cap repeated clicks on one product at its strongest signal.
        weight = strength[action] * 2 ** (-age / 604800) * (2 if age <= 1800 else 1)
        if weight > 0.001:
            scores[pid] = max(scores.get(pid, 0), weight)
    ordered = sorted(scores, key=scores.get, reverse=True)
    seeds = [pid for pid in ordered if pid not in hidden][:limit]
    return {pid: scores[pid] for pid in seeds}, hidden, [pid for pid in recent if pid not in hidden]


def user_profile(user_id):
    return activity_profile(db.find("interactions", {"user_id": user_id}))


def get_user_seed_product_ids(user_id, limit=20):
    return list(user_profile(user_id)[0])[:limit]


def get_popularity_recommendations(num_recs=8):
    if rec_system.df is None or rec_system.popularity_scores is None:
        return []
    top_indices = rec_system.popularity_scores.argsort()[::-1][:num_recs]
    results = rec_system.df.iloc[top_indices].copy()
    results["rec_strategy"] = "popularity_baseline"
    results["rec_score"] = rec_system.popularity_scores[top_indices]
    return results.to_dict("records")


# ------------------------------------------------------------------ v2 serving
def _v2():
    from ml.service import get_recommender
    return get_recommender()


def _hydrate_v2_recs(v2_recs):
    """Map v2 recommendation dicts (keyed by item_key) into the storefront
    product shape the frontend expects, enriching from the catalog when present."""
    catalog = bundled_products()

    hydrated = []
    for rec in v2_recs:
        pid = rec.get("item_key")
        if not pid:
            continue
        product = catalog.get(pid) or {}
        price = rec.get("price")
        merged = dict(product)
        merged.update(
            {
                "product_id": pid,
                "product_name": product.get("product_name") or rec.get("title") or pid,
                "category": product.get("category") or rec.get("category", "") or "",
                "img_link": product.get("img_link") or rec.get("image", "") or "",
                "discounted_price": product.get("discounted_price")
                or (f"${float(price):.2f}" if price not in (None, "") and float(price) == float(price) else ""),
                "brand": product.get("brand") or rec.get("brand", ""),
                "rec_strategy": rec.get("rec_strategy", "als"),
                "rec_score": float(rec.get("rec_score", 0) or 0),
            }
        )
        hydrated.append(merged)
    return hydrated


def get_v2_recommendations(user_id, num_recs=8, *, profile=None, diversify=False, allowed_keys=None):
    """Personalized v2 recommendations for a real app user via ALS seed fold-in."""
    recommender = _v2()
    if recommender is None:
        return []
    weights, hidden, _ = profile or user_profile(user_id)
    with INFERENCE.time():
        v2_recs = recommender.recommend_for_seeds(list(weights), weights=weights,
                                                   diversify=diversify, k=num_recs, allowed_keys=allowed_keys)
    v2_recs = [rec for rec in v2_recs if rec["item_key"] not in hidden]
    return _hydrate_v2_recs(v2_recs)


def get_v2_popularity(num_recs=8):
    recommender = _v2()
    if recommender is None:
        return []
    return _hydrate_v2_recs(recommender.popularity_items(num_recs))


def get_v2_similar(product_id, num_recs=8):
    recommender = _v2()
    if recommender is None:
        return None  # signal caller to fall back to v1
    return _hydrate_v2_recs(recommender.similar_items(product_id, num_recs))


def build_recommendation_explanation(rec, user_id=None, preferred_categories=None):
    strategy = rec.get("rec_strategy", "unknown")
    category = (rec.get("category") or "General").split("|")[0].strip()
    if strategy in ("hybrid_cf_popularity", "als_seed_foldin", "als_hybrid", "content_similar"):
        reason_type = "because_you_viewed"
        reason_text = f"Based on your activity in {category}."
    elif strategy == "popular_by_section":
        reason_type = "popular_in_category"
        reason_text = "A frequently reviewed pick from this section."
    elif strategy == "content_based_history":
        reason_type = "because_you_viewed"
        reason_text = f"Similar to items you explored in {category}."
    else:
        reason_type = "trending_now"
        reason_text = f"Trending right now among shoppers browsing {category}."

    if preferred_categories and any(cat in (rec.get("category") or "").lower() for cat in preferred_categories):
        reason_type = "popular_in_category"
        reason_text = f"Matches your saved preference for {category}."

    return {
        "reason_type": reason_type,
        "reason_text": reason_text,
        "strategy": strategy,
        "score": round(float(rec.get("rec_score", 0) or 0), 4),
    }


def get_cached_recommendations(user_id, variant, limit):
    return cache_get_json(f"recs:user:{user_id}:variant:{variant}:limit:{limit}")


def cache_recommendations(user_id, variant, limit, recs, ttl_seconds=600):
    return cache_set_json(f"recs:user:{user_id}:variant:{variant}:limit:{limit}", recs, ttl_seconds)


def get_cached_similar_products(product_id, limit):
    return cache_get_json(f"similar:v2:{product_id}:limit:{limit}")


def cache_similar_products(product_id, limit, products, ttl_seconds=3600):
    return cache_set_json(f"similar:v2:{product_id}:limit:{limit}", products, ttl_seconds)


def _increment_event_counters(event_type, timestamp=None, amount=1):
    event_type = sanitize_string(event_type, 30).lower()
    day = (timestamp or now_iso())[:10]
    increment_counter(f"metrics:{event_type}:{day}", amount)


def track_recommendation_impressions(experiment_key, variant, recommendations):
    today = datetime.now(timezone.utc).date().isoformat()
    increment_counter(f"metrics:impressions:{today}", len(recommendations))
    track_experiment_event(experiment_key, variant, "impression", len(recommendations))
    if redis_client is not None and recommendations:
        redis_client.pfadd(f"exp:{experiment_key}:{variant}:products", *[r["product_id"] for r in recommendations])
        increment_counter(f"exp:{experiment_key}:{variant}:lists")
        increment_counter(f"exp:{experiment_key}:{variant}:categories", len({r.get("category") for r in recommendations}))


def track_experiment_event(experiment_key, variant, event_type, amount=1):
    EVENTS.labels(variant, event_type).inc(amount)
    increment_counter(f"exp:{experiment_key}:{variant}:{event_type}", amount)


def get_analytics_summary(days=7):
    today = datetime.now(timezone.utc).date()
    event_types = ("impressions", "view", "click", "add_to_cart", "purchase")
    timeline = []
    totals = {event: 0 for event in event_types}

    for offset in range(days - 1, -1, -1):
        day = (today - timedelta(days=offset)).isoformat()
        day_metrics = {"day": day}
        for event in event_types:
            value = 0
            if redis_client is not None:
                raw = redis_client.get(f"metrics:{event}:{day}")
                value = int(raw or 0)
            day_metrics[event] = value
            totals[event] += value
        timeline.append(day_metrics)

    ctr = round((totals["click"] / totals["impressions"]) * 100, 2) if totals["impressions"] else 0.0
    conversion_rate = round((totals["purchase"] / totals["click"]) * 100, 2) if totals["click"] else 0.0

    return {
        "window_days": days,
        "totals": totals,
        "ctr": ctr,
        "conversion_rate": conversion_rate,
        "timeline": timeline,
    }


def get_experiment_summary(experiment_key=DEFAULT_EXPERIMENT_KEY):
    summary = {"experiment_key": experiment_key, "variants": [], "enabled": EXPERIMENT_ENABLED,
               "persistent": redis_client is not None}
    for variant in DEFAULT_EXPERIMENT_VARIANTS if EXPERIMENT_ENABLED else ("hybrid",):
        impressions = int(redis_client.get(f"exp:{experiment_key}:{variant}:impression") or 0) if redis_client else 0
        clicks = int(redis_client.get(f"exp:{experiment_key}:{variant}:click") or 0) if redis_client else 0
        purchases = int(redis_client.get(f"exp:{experiment_key}:{variant}:purchase") or 0) if redis_client else 0
        prefix = f"exp:{experiment_key}:{variant}"
        carts = int(redis_client.get(prefix + ":add_to_cart") or 0) if redis_client else 0
        lists = int(redis_client.get(prefix + ":lists") or 0) if redis_client else 0
        categories = int(redis_client.get(prefix + ":categories") or 0) if redis_client else 0
        products = (redis_client.pfcount(prefix + ":products") or 0) if redis_client else 0
        if redis_client:
            COVERAGE.labels(variant).set(min(1, products / len(bundled_products())))
        ctr = round((clicks / impressions) * 100, 2) if impressions else 0.0
        conversion_rate = round((purchases / clicks) * 100, 2) if clicks else 0.0
        summary["variants"].append(
            {
                "variant_key": variant,
                "impressions": impressions,
                "clicks": clicks,
                "cart_rate": round(100 * carts / impressions, 2) if impressions else 0,
                "categories_per_list": round(categories / lists, 2) if lists else 0,
                "unique_products_estimate": products,
                "purchases": purchases,
                "ctr": ctr,
                "conversion_rate": conversion_rate,
            }
        )
    return summary
