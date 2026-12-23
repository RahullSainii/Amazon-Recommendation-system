"""Bounded Prometheus labels, no product identifiers, user IDs or query strings."""
import hmac
import os
from time import perf_counter

from flask import Response, abort, g, request
from prometheus_client import Counter, Gauge, Histogram, generate_latest, CONTENT_TYPE_LATEST

REQUESTS = Histogram("shop_http_seconds", "HTTP response time", ["route", "status"])
INFERENCE = Histogram("shop_inference_seconds", "Live seed inference")
EVENTS = Counter("shop_events", "Attributed events", ["variant", "action"])
CACHE = Counter("shop_cache", "Read outcomes", ["layer", "result"])
COVERAGE = Gauge("shop_coverage", "Approximate lifetime catalog exposure", ["variant"])
READY = Gauge("shop_model_ready", "Model loaded by this worker")


def instrument(app):
    @app.before_request
    def start_timer():
        g.metrics_start = perf_counter()

    @app.after_request
    def record(response):
        if "metrics_start" in g:
            route = request.url_rule.rule if request.url_rule else "unmatched"
            REQUESTS.labels(route, str(response.status_code)).observe(perf_counter() - g.metrics_start)
        return response

    @app.get("/metrics")
    def scrape():
        token = os.getenv("METRICS_TOKEN")
        if not token or not hmac.compare_digest(request.headers.get("Authorization", "").encode(),
                                               f"Bearer {token}".encode()):
            abort(404)
        from ml.service import get_recommender
        READY.set(int(get_recommender() is not None))
        return Response(generate_latest(), content_type=CONTENT_TYPE_LATEST)
