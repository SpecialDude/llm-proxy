"""
config.py — all runtime settings pulled from environment variables.

Why env vars instead of config files?
  - The 12-Factor App methodology: config that differs between deployments
    (dev vs prod) belongs in the environment, not in code or files.
  - Secrets (ADMIN_PASSWORD, JWT_SECRET) never touch the filesystem.
  - docker-compose, systemd, and hosting panels all support env vars natively.

Usage: copy .env.example to .env, fill it in, docker-compose loads it automatically.
"""

import os
import secrets
from functools import lru_cache


class Settings:
    # Where to forward proxied requests
    ollama_url: str = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")

    # Admin panel password. MUST be overridden in production.
    admin_password: str = os.getenv("ADMIN_PASSWORD", "")

    # Secret used to sign admin JWT session tokens.
    # Generate a strong one with: python -c "import secrets; print(secrets.token_hex(32))"
    jwt_secret: str = os.getenv("JWT_SECRET", "")

    # How long an admin session lasts (seconds). Default: 8 hours.
    jwt_expire_seconds: int = int(os.getenv("JWT_EXPIRE_SECONDS", "28800"))

    # Path to the SQLite database file.
    db_path: str = os.getenv("DB_PATH", "data/proxy.db")

    # Port the app listens on inside the container.
    port: int = int(os.getenv("PORT", "8000"))

    # Whether to trust X-Forwarded-For headers (set True when behind nginx).
    behind_proxy: bool = os.getenv("BEHIND_PROXY", "true").lower() == "true"

    def validate(self) -> None:
        """Fail fast at startup if required config is missing."""
        errors = []
        if not self.admin_password:
            errors.append("ADMIN_PASSWORD is not set. Set a strong password.")
        if len(self.admin_password) < 12:
            errors.append("ADMIN_PASSWORD must be at least 12 characters.")
        if not self.jwt_secret:
            errors.append("JWT_SECRET is not set. Generate one and set it.")
        if len(self.jwt_secret) < 32:
            errors.append("JWT_SECRET must be at least 32 characters.")
        if errors:
            raise RuntimeError(
                "Configuration errors — fix your .env file:\n  " +
                "\n  ".join(errors)
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the singleton settings object (cached after first call)."""
    return Settings()
