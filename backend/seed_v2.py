"""
Seed the `products` catalog from the v2 dataset metadata (meta.jsonl), so the
storefront and the recommender share one item space (parent_asin).

Run:  python seed_v2.py
Reads backend/data/meta.jsonl (one JSON object per line).
Clears and repopulates the `products` collection.
"""

import json
import os

import gzip
import sys

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
META_JSONL = os.path.join(DATA_DIR, "meta.jsonl")

BATCH = 2000


def _price_str(raw):
    try:
        if raw in (None, ""):
            return ""
        f = float(str(raw).replace("$", "").replace(",", "").split("-")[0].strip())
        return f"${f:.2f}"
    except Exception:
        return ""


def _image(images):
    if isinstance(images, list):
        for key in ("large", "hi_res", "thumb"):
            for im in images:
                if isinstance(im, dict) and im.get(key):
                    return im[key]
    return ""


def _build_products():
    products = []
    with open(META_JSONL, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            asin = r.get("parent_asin")
            if not asin:
                continue
            cats = r.get("categories") or []
            price = _price_str(r.get("price"))
            products.append(
                {
                    "product_id": asin,
                    "product_name": (r.get("title") or asin)[:500],
                    "category": r.get("main_category") or (cats[-1] if cats else ""),
                    "discounted_price": price,
                    "actual_price": price,
                    "discount_percentage": "",
                    "rating": r.get("average_rating") or 0,
                    "rating_count": r.get("rating_number") or 0,
                    "about_product": " ".join(r.get("features") or [])[:1000],
                    "img_link": _image(r.get("images")),
                    "product_link": "",
                }
            )
    return products


def build_storefront():
    """Export public product fields only, without connecting to a database."""
    path = os.path.join(os.path.dirname(__file__), "storefront.jsonl.gz")
    with gzip.open(path, "wt", encoding="utf-8") as out:
        for item in _build_products():
            item["about_product"] = item["about_product"][:300]
            out.write(json.dumps({k: v for k, v in item.items() if v != ""}) + "\n")


def seed_products():
    from database import db

    if not os.path.exists(META_JSONL):
        raise FileNotFoundError(f"Metadata not found: {META_JSONL}")
    products = _build_products()
    print(f"Built {len(products)} product records from metadata.")

    db.delete_many("products", {})
    inserted = 0
    for i in range(0, len(products), BATCH):
        chunk = products[i : i + BATCH]
        db.insert_many("products", chunk)
        inserted += len(chunk)
        print(f"  inserted {inserted}/{len(products)}")
    print(f"Done. Seeded {inserted} products.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--storefront"]:
        build_storefront()
    elif len(sys.argv) == 1:
        seed_products()
    else:
        raise SystemExit("Usage: python seed_v2.py [--storefront]")
