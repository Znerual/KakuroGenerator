"""
Configuration settings for Kakuro Generator.
Manages secrets, OAuth credentials, and application settings.
"""

import os
import secrets
import sys
from typing import Optional
from urllib.parse import urlparse
from dotenv import load_dotenv

load_dotenv()

# Debug Mode
DEBUG = os.getenv("DEBUG", "False").lower() == "true"

# JWT Configuration
def _load_jwt_secret() -> str:
    """
    JWT_SECRET_KEY is required in production. For local development (DEBUG=true or
    APP_HOST on localhost) and in the packaged executable a random key is generated per start and put into the
    environment, so that every importer and reload worker sees the same one.
    """
    secret = os.getenv("JWT_SECRET_KEY")
    if secret:
        return secret
    host = urlparse(os.getenv("APP_HOST", "")).hostname
    # The packaged desktop executable is a local, single-machine installation
    if not (DEBUG or getattr(sys, "frozen", False) or host in ("localhost", "127.0.0.1", "::1")):
        raise RuntimeError(
            "JWT_SECRET_KEY is not set. Set it in the environment or .env, "
            "or set DEBUG=true for local development."
        )
    os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(32)
    return os.environ["JWT_SECRET_KEY"]


JWT_SECRET_KEY = _load_jwt_secret()
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30
REFRESH_TOKEN_EXPIRE_DAYS = 7

# OAuth Configuration
# Set these environment variables with your OAuth app credentials

# Google OAuth
GOOGLE_CLIENT_ID: Optional[str] = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET: Optional[str] = os.getenv("GOOGLE_CLIENT_SECRET")

# Facebook OAuth
FACEBOOK_CLIENT_ID: Optional[str] = os.getenv("FACEBOOK_CLIENT_ID")
FACEBOOK_CLIENT_SECRET: Optional[str] = os.getenv("FACEBOOK_CLIENT_SECRET")

# Apple OAuth
APPLE_CLIENT_ID: Optional[str] = os.getenv("APPLE_CLIENT_ID")  # Service ID
APPLE_TEAM_ID: Optional[str] = os.getenv("APPLE_TEAM_ID")
APPLE_KEY_ID: Optional[str] = os.getenv("APPLE_KEY_ID")
APPLE_PRIVATE_KEY: Optional[str] = os.getenv("APPLE_PRIVATE_KEY")  # Contents of .p8 file

# Application settings
APP_HOST = os.getenv("APP_HOST", "https://kakuro.servegame.com") # http://localhost:8008

# OAuth redirect URIs (constructed from APP_HOST)
GOOGLE_REDIRECT_URI = f"{APP_HOST}/auth/google/callback"
FACEBOOK_REDIRECT_URI = f"{APP_HOST}/auth/facebook/callback"
APPLE_REDIRECT_URI = f"{APP_HOST}/auth/apple/callback"

# Email Configuration (Resend)
RESEND_API_KEY: Optional[str] = os.getenv("RESEND_API_KEY")
RESEND_FROM_EMAIL: str = os.getenv("RESEND_FROM_EMAIL", "Kakuro Generator <onboarding@kakurogenerator.com>")

# Token expiration settings
EMAIL_VERIFICATION_EXPIRE_HOURS = 24
PASSWORD_RESET_EXPIRE_HOURS = 1


def is_google_configured() -> bool:
    """Check if Google OAuth is properly configured."""
    return bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET)


def is_facebook_configured() -> bool:
    """Check if Facebook OAuth is properly configured."""
    return bool(FACEBOOK_CLIENT_ID and FACEBOOK_CLIENT_SECRET)


def is_apple_configured() -> bool:
    """Check if Apple OAuth is properly configured."""
    return bool(APPLE_CLIENT_ID and APPLE_TEAM_ID and APPLE_KEY_ID and APPLE_PRIVATE_KEY)


def is_resend_configured() -> bool:
    """Check if Resend email service is properly configured."""
    return bool(RESEND_API_KEY)