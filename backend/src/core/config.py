from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str
    # Log every SQL statement *with parameters* (password hashes, tokens'
    # hashes, PII). Development debugging only.
    DB_ECHO: bool = False

    # --- authentication -------------------------------------------------
    # Required, no default: the app refuses to start without it.
    # Generate with: python -c "import secrets; print(secrets.token_urlsafe(64))"
    JWT_SECRET_KEY: SecretStr = Field(min_length=32)
    # HMAC algorithms only; the same secret signs and verifies.
    JWT_ALGORITHM: Literal["HS256", "HS384", "HS512"] = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=15, ge=1, le=60)
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(default=7, ge=1, le=90)
    JWT_ISSUER: str = "vyapaarsaathi-api"
    JWT_AUDIENCE: str = "vyapaarsaathi-dashboard"

    # Shared secret for the provider-neutral "generic" webhook. Unset means
    # the endpoint refuses every request (fails closed).
    GENERIC_WEBHOOK_SECRET: str | None = None
    # Max age of a signed webhook timestamp, to limit replays.
    WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS: int = 300

    # Transactional outbox worker.
    OUTBOX_MAX_ATTEMPTS: int = 8
    OUTBOX_BACKOFF_BASE_SECONDS: float = 5.0
    OUTBOX_BACKOFF_MAX_SECONDS: float = 3600.0
    # A PROCESSING claim older than this is treated as a crashed worker.
    OUTBOX_LEASE_SECONDS: int = 300
    OUTBOX_BATCH_SIZE: int = 50
    OUTBOX_POLL_INTERVAL_SECONDS: float = 2.0

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()