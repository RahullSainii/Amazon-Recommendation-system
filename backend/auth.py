"""
JWT auth: short-lived access tokens + longer-lived refresh tokens.

Design
------
- Access tokens are short-lived (ACCESS_TTL) and used on every request.
- Refresh tokens are longer-lived (REFRESH_TTL) and only used at /auth/refresh
  to mint new access tokens.
- Every token carries a unique ``jti`` so it can be revoked, a ``type``
  (access|refresh) so a refresh token can't be used as an access token, and a
  ``token_version`` that is compared against the user's current version so a
  password reset (which bumps the version) invalidates outstanding refresh
  tokens.
- Revocation uses a Redis denylist keyed by ``jti`` with a TTL equal to the
  token's remaining lifetime. If Redis is unavailable, revocation degrades to
  best-effort and short access-token lifetimes bound the exposure.
"""

import datetime
from datetime import timezone
import uuid
from functools import wraps

import jwt
from flask import jsonify, request

from config import Config
from redis_client import redis_client

ACCESS_TTL = datetime.timedelta(minutes=30)
REFRESH_TTL = datetime.timedelta(days=7)

ALGO = "HS256"


def _now():
    return datetime.datetime.now(timezone.utc)


def _encode(payload):
    return jwt.encode(payload, Config.SECRET_KEY, algorithm=ALGO)


def _base_payload(user_id, role, token_type, token_version, ttl):
    now = _now()
    return {
        "user_id": str(user_id),
        "role": role,
        "type": token_type,
        "token_version": int(token_version or 0),
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + ttl,
    }


def generate_access_token(user_id, role, token_version=0):
    return _encode(_base_payload(user_id, role, "access", token_version, ACCESS_TTL))


def generate_refresh_token(user_id, role, token_version=0):
    return _encode(_base_payload(user_id, role, "refresh", token_version, REFRESH_TTL))


def generate_tokens(user_id, role, token_version=0):
    """Return both tokens for a fresh login."""
    return {
        "access_token": generate_access_token(user_id, role, token_version),
        "refresh_token": generate_refresh_token(user_id, role, token_version),
    }


def decode_token(token):
    """Decode and validate signature/expiry. Raises jwt exceptions on failure."""
    return jwt.decode(token, Config.SECRET_KEY, algorithms=[ALGO])


# ------------------------------------------------------------------ revocation
def _revoke_key(jti):
    return f"revoked_jti:{jti}"


def revoke_jti(jti, expires_at=None):
    """Add a token's jti to the denylist until it would have expired anyway."""
    if not jti or redis_client is None:
        return False
    ttl = 0
    if expires_at is not None:
        ttl = int(expires_at - _now().timestamp())
    if ttl <= 0:
        ttl = int(REFRESH_TTL.total_seconds())
    try:
        redis_client.setex(_revoke_key(jti), ttl, "1")
        return True
    except Exception:
        return False


def is_revoked(jti):
    if not jti or redis_client is None:
        return False
    try:
        return redis_client.get(_revoke_key(jti)) is not None
    except Exception:
        return False


# ------------------------------------------------------------------ decorators
def _extract_bearer():
    auth_header = request.headers.get("Authorization", "")
    parts = auth_header.split()
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1]
    return None


def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = _extract_bearer()
        if not token:
            return jsonify({"message": "Token is missing!"}), 401

        try:
            data = decode_token(token)
        except Exception as e:
            return jsonify({"message": "Token is invalid!", "error": str(e)}), 401

        if data.get("type") != "access":
            return jsonify({"message": "Invalid token type."}), 401
        if is_revoked(data.get("jti")):
            return jsonify({"message": "Token has been revoked."}), 401

        request.user_id = data["user_id"]
        request.user_role = data.get("role", "user")
        request.token_jti = data.get("jti")
        request.token_exp = data.get("exp")
        return f(*args, **kwargs)

    return decorated


# ------------------------------------------------------------------ compatibility
def generate_token(user_id, role):
    """Backwards-compatible single access token helper."""
    return generate_access_token(user_id, role)
