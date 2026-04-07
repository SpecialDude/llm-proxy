"""
auth.py — two separate authentication concerns:

  1. API key auth (for proxy requests from external clients)
     Keys arrive as "Authorization: Bearer llmp_..." or "X-API-Key: llmp_..."
     We look up the hash in the DB and reject unknown/inactive keys.

  2. Admin JWT auth (for the admin panel's own API calls)
     The admin logs in with a password, gets a short-lived JWT, and uses that
     token for subsequent API key management calls.

Why JWTs for the admin session instead of a database session table?
  JWTs are self-contained — the server doesn't need to store session state.
  For a single-admin tool like this, a signed JWT is simple and sufficient.
  The trade-off is that you can't forcibly invalidate a JWT before it expires
  (no revocation without a denylist), but since admin sessions are short-lived
  (8h default) and the secret is server-side only, this is an acceptable risk.

Why SHA-256 for API keys rather than bcrypt?
  bcrypt is designed for *low-entropy* secrets like passwords — it deliberately
  slows down hashing to make brute-force expensive. Our API keys are 256 bits
  of random data. There is no feasible brute-force attack against that — a fast
  SHA-256 lookup is both secure AND doesn't add latency to every proxy request.
"""

import hmac
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import Header, HTTPException, status

from app.config import get_settings
from app.database import validate_api_key, ApiKey


# ---------------------------------------------------------------------------
# Admin JWT
# ---------------------------------------------------------------------------

def create_admin_token() -> str:
    """Issue a signed JWT for the admin. Called after successful password check."""
    settings = get_settings()
    payload = {
        "sub": "admin",
        "exp": datetime.now(timezone.utc) + timedelta(seconds=settings.jwt_expire_seconds),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def verify_admin_token(token: str) -> bool:
    """
    Validate an admin JWT. Returns True if valid and not expired.
    jwt.decode() raises exceptions for expired/invalid tokens — we catch all.
    """
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        return payload.get("sub") == "admin"
    except jwt.PyJWTError:
        return False


def check_admin_password(password: str) -> bool:
    """
    Compare submitted password against the configured admin password.

    hmac.compare_digest() performs a constant-time comparison to prevent
    timing attacks. A naive `password == settings.admin_password` leaks
    information: the comparison returns earlier when the strings diverge,
    so an attacker can measure response time to guess the password char by char.
    constant-time comparison always takes the same time regardless of match.
    """
    settings = get_settings()
    return hmac.compare_digest(password.encode(), settings.admin_password.encode())


# ---------------------------------------------------------------------------
# FastAPI dependency: require valid admin JWT
# ---------------------------------------------------------------------------

async def require_admin(authorization: str = Header(default="")) -> None:
    """
    FastAPI dependency injected into admin routes.
    Expects: Authorization: Bearer <jwt>
    """
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token or not verify_admin_token(token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired admin session. Please log in again.",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ---------------------------------------------------------------------------
# FastAPI dependency: require valid API key (for proxy routes)
# ---------------------------------------------------------------------------

async def require_api_key(
    authorization: str = Header(default=""),
    x_api_key: str = Header(default="", alias="X-API-Key"),
) -> ApiKey:
    """
    FastAPI dependency injected into the proxy route.

    Accepts the key in two places (OpenAI SDK uses Authorization: Bearer,
    some clients prefer X-API-Key). Whichever is present wins.
    """
    raw_key: str = ""

    if authorization:
        scheme, _, candidate = authorization.partition(" ")
        if scheme.lower() == "bearer":
            raw_key = candidate

    if not raw_key and x_api_key:
        raw_key = x_api_key

    if not raw_key or not raw_key.startswith("llmp_"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed API key. Use 'Authorization: Bearer llmp_...'",
        )

    api_key = await validate_api_key(raw_key)
    if api_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked API key.",
        )

    return api_key
