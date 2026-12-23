"""Read-only storefront fallback for deployments without a populated product store."""
import gzip
import json
import logging
from functools import lru_cache
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from database import db, using_postgres

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def bundled_products():
    with gzip.open(Path(__file__).with_name("storefront.jsonl.gz"), "rt", encoding="utf-8") as stream:
        return {item["product_id"]: item for item in map(json.loads, stream)}


def catalog_page(offset, limit, search="", category=""):
    items = None
    try:
        if using_postgres():
            page = db.catalog_page(offset, limit, search, category)
            if page is not None:
                return page
        else:
            items = db.get_collection("products")
    except SQLAlchemyError:
        logger.warning("Product query failed, using bundled storefront")
    if not items:
        items = list(bundled_products().values())
    if search:
        items = [p for p in items if search.lower() in (p.get("product_name") or "").lower()]
    if category:
        items = [p for p in items if (p.get("category") or "").split("|")[0].strip() == category]
    return items[offset:offset + limit], len(items)


def lookup_product(product_id):
    try:
        product = db.find_one("products", {"product_id": product_id})
        if product or db.find_one("products", {}):
            return product
    except SQLAlchemyError:
        logger.warning("Product lookup failed, using bundled storefront")
    return bundled_products().get(product_id)
