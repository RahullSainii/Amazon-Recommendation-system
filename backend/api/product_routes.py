from flask import jsonify, request

from catalog import catalog_page
from departments import RULES, department_page
from ml_model import rec_system

from . import api_bp
from .services import cache_similar_products, get_cached_similar_products, get_v2_similar
from .utils import get_product_record
from .validators import bounded_int_arg


@api_bp.route("/products", methods=["GET"])
def get_products():
    limit = bounded_int_arg("limit", 20, 1, 100)
    offset = bounded_int_arg("offset", 0, 0, 10000000)
    section = request.args.get("section")
    search = request.args.get("q", "").strip()[:500]
    price = bounded_int_arg("price", 0, 0, 100000)
    rating = bounded_int_arg("rating", 0, 0, 5)
    if section:
        if section not in RULES:
            return jsonify(message="Unknown section"), 400
        items, total = department_page(section, offset, limit, search, price, rating)
    else:
        items, total = catalog_page(offset, limit, search,
                                    request.args.get("category", "").strip()[:500], price, rating)
    if request.args.get("paginate") == "1":
        return jsonify(items=items, total=total)
    return jsonify(items)


@api_bp.route("/products/<product_id>", methods=["GET"])
def get_product_details(product_id):
    product = get_product_record(product_id)
    if not product:
        return jsonify({"message": "Product not found"}), 404
    return jsonify(product), 200


@api_bp.route("/products/<product_id>/similar", methods=["GET"])
def get_similar_products(product_id):
    limit = bounded_int_arg("limit", 5, 1, 20)
    cached = get_cached_similar_products(product_id, limit)
    if cached:
        return jsonify(cached), 200
    # Prefer the v2 content index; fall back to v1 when v2 is unavailable.
    results = get_v2_similar(product_id, limit)
    if results is None:
        results = rec_system.get_similar_products(product_id, limit)
    cache_similar_products(product_id, limit, results)
    return jsonify(results), 200
