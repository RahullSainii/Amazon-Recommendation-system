"""
Structured logging + request observability.

Provides:
  - configure_logging(): JSON log formatter on the root logger.
  - init_observability(app): per-request id + latency logging, an
    ``X-Request-ID`` response header, JSON error handlers, and lightweight
    Redis request/error counters.

Logs are emitted as single-line JSON so they can be ingested by any log
platform (CloudWatch, Loki, Datadog, etc.) without extra parsing.
"""

import json
import logging
import time
import uuid

from flask import g, jsonify, request
from werkzeug.exceptions import HTTPException

REQUEST_ID_HEADER = "X-Request-ID"

_EXTRA_FIELDS = (
    "request_id",
    "method",
    "path",
    "status",
    "latency_ms",
    "user_id",
    "remote_addr",
)


class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for field in _EXTRA_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                entry[field] = value
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging(level=logging.INFO):
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)


logger = logging.getLogger("app.request")


def _increment_request_counters(status_code):
    """Best-effort daily request/error counters in Redis."""
    try:
        from datetime import datetime, timezone

        from redis_client import increment_counter

        day = datetime.now(timezone.utc).date().isoformat()
        increment_counter(f"http:requests:{day}")
        if status_code >= 500:
            increment_counter(f"http:errors:{day}")
    except Exception:
        pass


def init_observability(app):
    @app.before_request
    def _start_timer():
        g._start_perf = time.perf_counter()
        g.request_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex

    @app.after_request
    def _security_headers(response):
        # Conservative defaults suitable for a JSON API.
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
        response.headers.setdefault(
            "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
        )
        return response

    @app.after_request
    def _log_request(response):
        start = getattr(g, "_start_perf", None)
        latency_ms = round((time.perf_counter() - start) * 1000, 2) if start else None
        request_id = getattr(g, "request_id", None)
        if request_id:
            response.headers[REQUEST_ID_HEADER] = request_id

        logger.info(
            "request",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.path,
                "status": response.status_code,
                "latency_ms": latency_ms,
                "user_id": getattr(request, "user_id", None),
                "remote_addr": request.remote_addr,
            },
        )
        _increment_request_counters(response.status_code)
        return response

    @app.errorhandler(HTTPException)
    def _handle_http_exception(exc):
        request_id = getattr(g, "request_id", None)
        return (
            jsonify({"message": exc.description, "request_id": request_id}),
            exc.code,
        )

    @app.errorhandler(Exception)
    def _handle_unexpected(exc):
        request_id = getattr(g, "request_id", None)
        logger.exception(
            "unhandled_exception",
            extra={
                "request_id": request_id,
                "method": request.method,
                "path": request.path,
            },
        )
        return (
            jsonify({"message": "Internal server error", "request_id": request_id}),
            500,
        )
