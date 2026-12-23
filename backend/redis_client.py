import json
from functools import wraps
from time import monotonic

try:
    from redis import Redis
except ImportError:  # pragma: no cover - dependency may be installed later
    Redis = None

from config import Config
from monitoring import CACHE


def get_redis():
    if Redis is None or not Config.REDIS_URL:
        return None
    try:
        client = Redis.from_url(Config.REDIS_URL, decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
        client.ping()
        return client
    except Exception:
        return None


class OptionalRedis:
    """Drop telemetry when Redis is down. Avoid repeated timeouts during outages."""
    def __init__(self, client):
        self.client = client
        self.retry_at = 0

    def __getattr__(self, name):
        method = getattr(self.client, name)

        @wraps(method)
        def call(*args, **kwargs):
            if monotonic() < self.retry_at:
                return None
            try:
                return method(*args, **kwargs)
            except Exception:
                self.retry_at = monotonic() + 30
                CACHE.labels("redis", "error").inc()
                return None
        return call


_connection = get_redis()
redis_client = OptionalRedis(_connection) if _connection is not None else None


def redis_available():
    return redis_client is not None


def cache_get_json(key):
    if redis_client is None:
        return None
    try:
        value = redis_client.get(key)
    except Exception:
        CACHE.labels("redis", "error").inc()
        return None
    CACHE.labels("redis", "hit" if value else "miss").inc()
    if not value:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return None


def cache_set_json(key, value, ttl_seconds):
    if redis_client is None:
        return False
    return bool(redis_client.setex(key, ttl_seconds, json.dumps(value)))


def increment_counter(key, amount=1):
    if redis_client is None:
        return None
    return redis_client.incrby(key, amount)
