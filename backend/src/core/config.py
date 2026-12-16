from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    DATABASE_URL: str

    # Shared secret for the provider-neutral "generic" webhook. Unset means
    # the endpoint refuses every request (fails closed).
    GENERIC_WEBHOOK_SECRET: str | None = None
    # Max age of a signed webhook timestamp, to limit replays.
    WEBHOOK_TIMESTAMP_TOLERANCE_SECONDS: int = 300

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()