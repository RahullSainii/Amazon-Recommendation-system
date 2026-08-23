"""
Application configuration with environment variable management.
"""

import os
from dotenv import load_dotenv

# Let platform env vars win in production, while still supporting local .env files.
load_dotenv(override=False)


class Config:
    """Base configuration."""

    # Sentinel used only for local development when no secret is provided.
    DEV_FALLBACK_SECRET = "dev-fallback-replace-me"

    # Database
    DB_BACKEND = os.getenv("DB_BACKEND", "postgres" if os.getenv("DATABASE_URL") else "json").lower()
    DATABASE_URL = os.getenv("DATABASE_URL", "")
    DIRECT_URL = os.getenv("DIRECT_URL", "")
    MONGO_URI = os.getenv("MONGO_URI", "")
    DB_NAME = os.getenv("DB_NAME", "amazon_recsys")
    REDIS_URL = os.getenv("REDIS_URL", "")
    RATE_LIMIT_STORAGE_URI = REDIS_URL or "memory://"

    # JWT
    SECRET_KEY = os.getenv("SECRET_KEY") or os.getenv("JWT_SECRET_KEY") or DEV_FALLBACK_SECRET

    # App
    APP_ENV = os.getenv("APP_ENV", "development")
    APP_NAME = os.getenv("APP_NAME", "AmazonRecs")
    DEBUG = APP_ENV == "development"
    RUN_ML_EVAL_ON_STARTUP = os.getenv("RUN_ML_EVAL_ON_STARTUP", "false").lower() == "true"
    LOAD_ML_ON_STARTUP = os.getenv("LOAD_ML_ON_STARTUP", "true").lower() == "true"

    # Google OAuth (Sign in with Google). Client IDs are public by design.
    GOOGLE_CLIENT_ID = (
        os.getenv("GOOGLE_CLIENT_ID")
        or os.getenv("VITE_GOOGLE_CLIENT_ID")
        or os.getenv("REACT_APP_GOOGLE_CLIENT_ID")
        or ""
    )

    # SMTP
    SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
    SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USERNAME = os.getenv("SMTP_USERNAME", "")
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_SENDER_EMAIL = os.getenv("SMTP_SENDER_EMAIL", "")

    # ML Model
    MODEL_CACHE_DIR = os.path.join(os.path.dirname(__file__), "models")
    DATA_DIR = os.path.join(os.path.dirname(__file__), "data")

    @classmethod
    def validate(cls):
        """
        Fail closed on misconfiguration in production.

        Uses explicit exceptions (not ``assert``) so the checks survive
        running under ``python -O``, where assertions are stripped.
        """
        if cls.APP_ENV != "production":
            return

        errors = []
        if not cls.SECRET_KEY or cls.SECRET_KEY == cls.DEV_FALLBACK_SECRET:
            errors.append("SECRET_KEY must be set to a non-default value in production.")
        if cls.DB_BACKEND == "postgres" and not cls.DATABASE_URL:
            errors.append("DATABASE_URL must be set in production when DB_BACKEND=postgres.")
        elif cls.DB_BACKEND == "mongo" and not cls.MONGO_URI:
            errors.append("MONGO_URI must be set in production when DB_BACKEND=mongo.")

        if errors:
            raise RuntimeError(
                "Invalid production configuration:\n  - " + "\n  - ".join(errors)
            )
