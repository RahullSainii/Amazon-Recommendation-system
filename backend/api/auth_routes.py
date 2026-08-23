import os
import random
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
from flask import jsonify
from sqlalchemy.exc import IntegrityError

from flask import request

from auth import (
    decode_token,
    generate_access_token,
    generate_tokens,
    is_revoked,
    revoke_jti,
    token_required,
)
from database import db
from extensions import limiter

from config import Config

from . import api_bp
from .services import initialize_user_state
from .utils import now_iso, sanitize_string, send_reset_email, validate_email
from .validators import error_response, json_body, required_fields


def _issue_login_response(user):
    """Build the standard auth response (access + refresh tokens + user)."""
    user_id = user.get("_id") or user.get("email") or str(uuid.uuid4())
    token_version = int(user.get("token_version", 0) or 0)
    tokens = generate_tokens(user_id, user.get("role", "user"), token_version)
    return jsonify(
        {
            "token": tokens["access_token"],
            "access_token": tokens["access_token"],
            "refresh_token": tokens["refresh_token"],
            "user": {
                "id": str(user_id),
                "username": user.get("username", "User"),
                "email": user["email"],
                "role": user.get("role", "user"),
            },
        }
    ), 200


@api_bp.route("/auth/signup", methods=["POST"])
@limiter.limit("10 per minute")
def signup():
    data = json_body()
    username = sanitize_string(data.get("username", "").strip(), 50)
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")

    missing = required_fields({"username": username, "email": email, "password": password}, "username", "email", "password")
    if missing:
        return error_response("username, email and password are required")
    if not validate_email(email):
        return error_response("Invalid email format")
    if len(password) < 6:
        return error_response("Password must be at least 6 characters")
    if db.find_one("users", {"email": email}):
        return error_response("User already exists")

    user = {
        "_id": str(uuid.uuid4()),
        "username": username,
        "email": email,
        "password_hash": bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8"),
        "role": "user",
        "token_version": 0,
        "created_at": now_iso(),
    }
    try:
        db.insert_one("users", user)
    except IntegrityError:
        # A concurrent signup won the race; the DB unique index on email is the
        # authoritative guard even when the check above passed.
        return error_response("User already exists")
    initialize_user_state(user["_id"])
    return jsonify({"message": "User created successfully"}), 201


@api_bp.route("/auth/login", methods=["POST"])
@limiter.limit("5 per minute")
def login():
    data = json_body()
    email = data.get("email", "").strip().lower()
    password = data.get("password", "")
    if not email or not password:
        return error_response("Email and password are required")

    user = db.find_one("users", {"email": email})
    if not user or not bcrypt.checkpw(password.encode("utf-8"), user["password_hash"].encode("utf-8")):
        return error_response("Invalid credentials", 401)

    return _issue_login_response(user)


@api_bp.route("/auth/google", methods=["POST"])
@limiter.limit("20 per minute")
def google_login():
    if not Config.GOOGLE_CLIENT_ID:
        return error_response("Google sign-in is not configured on the server.", 503)

    data = json_body()
    credential = data.get("credential") or data.get("id_token") or ""
    if not credential:
        return error_response("Missing Google credential", 400)

    # Verify the ID token's signature, audience and issuer with Google.
    try:
        from google.oauth2 import id_token as google_id_token
        from google.auth.transport import requests as google_requests

        claims = google_id_token.verify_oauth2_token(
            credential, google_requests.Request(), Config.GOOGLE_CLIENT_ID
        )
    except Exception as exc:
        return error_response("Invalid Google credential", 401, error=str(exc))

    if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        return error_response("Invalid token issuer", 401)
    if not claims.get("email_verified", False):
        return error_response("Google account email is not verified", 401)

    email = (claims.get("email") or "").strip().lower()
    if not email:
        return error_response("Google account has no email", 401)

    user = db.find_one("users", {"email": email})
    if not user:
        username = sanitize_string(claims.get("name") or email.split("@")[0], 50)
        user = {
            "_id": str(uuid.uuid4()),
            "username": username,
            "email": email,
            # OAuth users have no local password; store a random unusable hash.
            "password_hash": bcrypt.hashpw(uuid.uuid4().hex.encode("utf-8"), bcrypt.gensalt()).decode("utf-8"),
            "role": "user",
            "auth_provider": "google",
            "google_sub": claims.get("sub"),
            "avatar_url": claims.get("picture"),
            "token_version": 0,
            "created_at": now_iso(),
        }
        try:
            db.insert_one("users", user)
        except IntegrityError:
            user = db.find_one("users", {"email": email})
        else:
            initialize_user_state(user["_id"])

    return _issue_login_response(user)


@api_bp.route("/auth/refresh", methods=["POST"])
@limiter.limit("30 per hour")
def refresh():
    data = json_body()
    refresh_token = data.get("refresh_token", "")
    if not refresh_token:
        return error_response("refresh_token is required", 401)

    try:
        payload = decode_token(refresh_token)
    except Exception as exc:
        return error_response("Invalid refresh token", 401, error=str(exc))

    if payload.get("type") != "refresh":
        return error_response("Invalid token type", 401)
    if is_revoked(payload.get("jti")):
        return error_response("Refresh token has been revoked", 401)

    user = db.find_one("users", {"_id": payload.get("user_id")})
    if not user:
        return error_response("User not found", 401)
    if int(user.get("token_version", 0) or 0) != int(payload.get("token_version", 0) or 0):
        return error_response("Session expired. Please log in again.", 401)

    access = generate_access_token(
        payload["user_id"], user.get("role", "user"), int(user.get("token_version", 0) or 0)
    )
    return jsonify({"token": access, "access_token": access}), 200


@api_bp.route("/auth/logout", methods=["POST"])
@token_required
def logout():
    # Revoke the current access token immediately (best-effort via Redis).
    revoke_jti(getattr(request, "token_jti", None), getattr(request, "token_exp", None))
    # If the client also sends its refresh token, revoke that too.
    refresh_token = json_body().get("refresh_token")
    if refresh_token:
        try:
            payload = decode_token(refresh_token)
            if payload.get("type") == "refresh":
                revoke_jti(payload.get("jti"), payload.get("exp"))
        except Exception:
            pass
    return jsonify({"message": "Logged out"}), 200


@api_bp.route("/auth/forget-password", methods=["POST"])
@limiter.limit("5 per hour")
def forget_password():
    data = json_body()
    email = data.get("email", "").strip().lower()
    if not email:
        return error_response("Email is required")

    user = db.find_one("users", {"email": email})
    if not user:
        return jsonify({"message": "If a user with that email exists, a reset code has been sent."}), 200

    reset_code = str(random.randint(100000, 999999))
    reset_code_hash = bcrypt.hashpw(reset_code.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    db.update_one(
        "users",
        {"email": email},
        {
            "$set": {
                # Store only a hash of the reset code, never the plaintext.
                "reset_code_hash": reset_code_hash,
                "reset_code_expires": expires_at,
                "reset_attempts": 0,
                # Clear any legacy plaintext code from earlier versions.
                "reset_code": None,
            }
        },
    )

    email_sent = False
    email_error = None
    try:
        email_sent, email_error = send_reset_email(email, reset_code)
    except Exception as exc:  # pragma: no cover - defensive path
        email_error = str(exc)

    app_env = os.getenv("APP_ENV", "development").lower()
    if not email_sent and app_env != "production":
        return jsonify(
            {
                "message": "SMTP not configured. Using development fallback reset code.",
                "reset_code": reset_code,
                "email_error": email_error,
            }
        ), 200
    if not email_sent:
        return error_response("Could not send reset email right now. Please try again later.", 500)

    return jsonify({"message": "A reset code has been sent to your email"}), 200


@api_bp.route("/auth/reset-password", methods=["POST"])
@limiter.limit("10 per hour")
def reset_password():
    data = json_body()
    email = data.get("email", "").strip().lower()
    code = data.get("code", "").strip()
    new_password = data.get("new_password", "")

    if not all([email, code, new_password]):
        return error_response("All fields are required")
    if len(new_password) < 6:
        return error_response("Password must be at least 6 characters")

    user = db.find_one("users", {"email": email})
    if not user:
        return error_response("Invalid email or code")

    reset_code_hash = user.get("reset_code_hash")
    if not reset_code_hash:
        return error_response("Invalid or expired reset code")

    # Cap the number of verification attempts to defeat brute-forcing the
    # 6-digit code within its validity window.
    MAX_RESET_ATTEMPTS = 5
    attempts = int(user.get("reset_attempts", 0) or 0)
    if attempts >= MAX_RESET_ATTEMPTS:
        db.update_one(
            "users",
            {"email": email},
            {"$set": {"reset_code_hash": None, "reset_code_expires": None, "reset_attempts": 0}},
        )
        return error_response("Too many attempts. Request a new reset code.", 429)

    expires = user.get("reset_code_expires")
    if expires:
        try:
            if datetime.now(timezone.utc) > datetime.fromisoformat(expires):
                return error_response("Reset code has expired. Request a new one.")
        except ValueError:
            return error_response("Invalid reset code metadata. Request a new code.")

    if not bcrypt.checkpw(code.encode("utf-8"), reset_code_hash.encode("utf-8")):
        db.update_one(
            "users",
            {"email": email},
            {"$set": {"reset_attempts": attempts + 1}},
        )
        return error_response("Invalid or expired reset code")

    password_hash = bcrypt.hashpw(new_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
    # Bump token_version so any outstanding refresh tokens are invalidated;
    # existing access tokens die naturally within their short TTL.
    new_token_version = int(user.get("token_version", 0) or 0) + 1
    db.update_one(
        "users",
        {"email": email},
        {
            "$set": {
                "password_hash": password_hash,
                "token_version": new_token_version,
                "reset_code_hash": None,
                "reset_code": None,
                "reset_code_expires": None,
                "reset_attempts": 0,
            }
        },
    )
    return jsonify({"message": "Password has been reset successfully"}), 200
