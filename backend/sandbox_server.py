"""Disposable loopback-only benchmark and browser fixture, with real inference."""
import os
import tempfile
from pathlib import Path

os.environ.update(APP_ENV="development", DB_BACKEND="json", DATABASE_URL="", DIRECT_URL="",
                  REDIS_URL="", SECRET_KEY=os.urandom(32).hex(), LOAD_ML_ON_STARTUP="false",
                  SMTP_HOST="", SMTP_USERNAME="", SMTP_PASSWORD="", METRICS_TOKEN="local-test")

from json_db import db

with tempfile.TemporaryDirectory() as directory:
    db.data_dir = directory
    from app import app
    from flask import send_from_directory
    build = Path(__file__).resolve().parents[1] / "frontend" / "build"
    app.static_folder = str(build / "static")
    def storefront():
        response = send_from_directory(build, "index.html")
        response.headers["Content-Security-Policy"] = "default-src 'self'; img-src 'self' https: data:; style-src 'self' 'unsafe-inline' https:; font-src 'self' https:"
        return response

    app.view_functions["index"] = storefront

    @app.get("/<path:route>")
    def spa(route):
        if route == "amazon-brand-logo.webp":
            return send_from_directory(build, route)
        return storefront()

    app.run(host="127.0.0.1", port=5086, threaded=True, debug=False, use_reloader=False)
