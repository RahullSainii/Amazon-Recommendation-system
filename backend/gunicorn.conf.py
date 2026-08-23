"""
Gunicorn configuration for the Flask API.

Tuning notes
------------
- ``gthread`` worker with a small worker count + threads gives request
  concurrency without multiplying the in-memory ML model across many processes.
- ``preload_app`` is intentionally False: the app opens a Redis connection at
  import time, and preloading would share that socket across forked workers.
- ``timeout`` is generous because the first request can trigger lazy loading of
  the v2 recommender artefacts.
"""

import os

bind = f"0.0.0.0:{os.environ.get('PORT', '5000')}"

# Keep worker count low (each worker holds its own model copy); scale with
# threads instead. Override via WEB_CONCURRENCY / GUNICORN_THREADS.
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
worker_class = "gthread"

timeout = int(os.environ.get("GUNICORN_TIMEOUT", "120"))
graceful_timeout = int(os.environ.get("GUNICORN_GRACEFUL_TIMEOUT", "30"))
keepalive = 5

preload_app = False

# Log to stdout/stderr so the platform captures them.
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOGLEVEL", "info")
