"""
Shared Flask extension instances.

Keeping the limiter here (instead of constructing it inside ``create_app``)
lets individual route modules attach explicit per-endpoint limits via the
``@limiter.limit(...)`` decorator, which is the supported flask-limiter usage.
"""

from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from config import Config
from redis_client import redis_available


def _storage_uri():
    """Prefer Redis so limits are shared across gunicorn workers.

    Falls back to in-process memory storage when Redis is unavailable. Note
    that memory storage is per-worker, so multi-worker deployments should set
    REDIS_URL for correct global limits.
    """
    if Config.REDIS_URL and redis_available():
        return Config.REDIS_URL
    return "memory://"


limiter = Limiter(
    key_func=get_remote_address,
    default_limits=["200 per minute"],
    storage_uri=_storage_uri(),
)
