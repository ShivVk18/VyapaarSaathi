from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str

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