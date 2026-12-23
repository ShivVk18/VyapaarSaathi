from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


WhatsAppTemplate = Literal["QUOTATION", "FOLLOWUP", "ORDER_CONFIRMED", "PAYMENT_REMINDER", "CHOOSE_DISTRIBUTOR", "HELP"]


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

    # Public sign-up (POST /auth/register). Off: distributors are created with the CLI.
    REGISTRATION_ENABLED: bool = True
    # Sign-in attempts per client address and e-mail, per minute (in-process limiter).
    AUTH_RATE_LIMIT_PER_MINUTE: int = Field(default=10, ge=1)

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

    # Background jobs (src.workers.job_worker): notifications and reminders.
    JOB_MAX_ATTEMPTS: int = Field(default=5, ge=1, le=50)
    JOB_BACKOFF_BASE_SECONDS: float = 10.0
    JOB_BACKOFF_MAX_SECONDS: float = 3600.0
    # A PROCESSING job whose lease ran out is treated as a crashed worker.
    JOB_LEASE_SECONDS: int = Field(default=300, ge=10)
    JOB_BATCH_SIZE: int = Field(default=20, ge=1, le=500)
    JOB_POLL_INTERVAL_SECONDS: float = 2.0

    # Dashboard analytics.
    # Free stock at or below this counts as low stock, unless the product's
    # inventory row sets its own low_stock_threshold.
    LOW_STOCK_DEFAULT_THRESHOLD: Decimal = Field(default=Decimal("10"), ge=0, max_digits=14, decimal_places=3)
    # Upper bound for one analytics query, so a heavy report cannot hold a
    # connection (it takes no row locks, so it never blocks order processing).
    DASHBOARD_STATEMENT_TIMEOUT_MS: int = Field(default=10_000, ge=100, le=120_000)

    # --- AI order processing -----------------------------------------------
    # "none" runs the deterministic rule engine only (no external calls).
    # "openai" speaks the OpenAI-compatible Chat Completions API (OpenAI or
    # any compatible server via AI_LLM_BASE_URL); "ollama" the Ollama API.
    AI_LLM_PROVIDER: Literal["none", "openai", "ollama"] = "none"
    AI_LLM_MODEL: str | None = None
    AI_LLM_BASE_URL: str | None = None
    AI_LLM_API_KEY: SecretStr | None = None
    # How structured output is requested: "auto" picks the provider's best
    # supported mode; "prompt" only asks for JSON in the prompt (for models
    # without native structured output). Output is always Pydantic-validated.
    AI_LLM_STRUCTURED_OUTPUT: Literal["auto", "json_schema", "json_object", "prompt"] = "auto"
    AI_LLM_TIMEOUT_SECONDS: float = Field(default=20.0, gt=0, le=120)
    AI_LLM_MAX_RETRIES: int = Field(default=2, ge=0, le=5)
    AI_LLM_TEMPERATURE: float = Field(default=0.0, ge=0, le=1)
    # Longer retailer messages are truncated before analysis.
    AI_MAX_MESSAGE_CHARS: int = Field(default=2000, ge=100, le=10000)
    # Upper bound for one line's quantity; larger values need a human.
    AI_MAX_LINE_QUANTITY: int = Field(default=10000, ge=1)
    # An identical order from the same retailer within this window is
    # treated as a possible duplicate and needs explicit confirmation.
    AI_DUPLICATE_ORDER_WINDOW_MINUTES: int = Field(default=30, ge=0)
    # A message stuck in analysis longer than this may be re-claimed.
    AI_PROCESSING_LEASE_SECONDS: int = Field(default=300, ge=30)
    # A malformed model answer is re-asked this many times (0 = rejected at
    # once and the deterministic fallback is used).
    AI_LLM_REPAIR_ATTEMPTS: int = Field(default=0, ge=0, le=2)
    # Circuit breaker: after this many consecutive provider outages the LLM
    # is skipped (rules only) for AI_LLM_CIRCUIT_RESET_SECONDS.
    AI_LLM_CIRCUIT_FAILURE_THRESHOLD: int = Field(default=5, ge=1)
    AI_LLM_CIRCUIT_RESET_SECONDS: float = Field(default=60.0, gt=0)
    # Optional, for cost reporting only (currency per 1,000 tokens).
    AI_LLM_COST_PER_1K_INPUT_TOKENS: float | None = Field(default=None, ge=0)
    AI_LLM_COST_PER_1K_OUTPUT_TOKENS: float | None = Field(default=None, ge=0)

    # Confidence policy. Scores are heuristic, not calibrated probabilities;
    # the defaults come from the evaluation sweep (see evaluation/README.md).
    # Intent: >= HIGH proceeds to validation, >= LOW asks for clarification,
    # below LOW asks the retailer to rephrase (and escalates if it repeats).
    AI_INTENT_HIGH_CONFIDENCE: float = Field(default=0.7, ge=0, le=1)
    AI_INTENT_LOW_CONFIDENCE: float = Field(default=0.45, ge=0, le=1)
    # Product matching: a product is selected at >= MATCH with a clear lead
    # over the runner-up; candidates >= CANDIDATE are offered as options.
    AI_PRODUCT_MATCH_THRESHOLD: float = Field(default=0.75, ge=0, le=1)
    AI_PRODUCT_CANDIDATE_THRESHOLD: float = Field(default=0.55, ge=0, le=1)
    AI_PRODUCT_CLEAR_LEAD: float = Field(default=0.08, ge=0, le=1)

    # Escalation to a human (conversation status NEEDS_HUMAN).
    # Consecutive clarification requests that made no progress.
    AI_MAX_STALLED_CLARIFICATIONS: int = Field(default=3, ge=1)
    # Consecutive messages the engine could not understand while degraded
    # (provider failure, invalid output) or failed processing attempts.
    AI_MAX_UNDERSTANDING_FAILURES: int = Field(default=3, ge=1)
    # Security-flagged messages within one conversation.
    AI_MAX_SECURITY_FLAGS: int = Field(default=2, ge=1)

    # --- WhatsApp messaging --------------------------------------------------
    # Inbound messages that arrive through a webhook are analysed by the AI
    # engine after the webhook is acknowledged, and its reply is queued.
    INBOUND_AUTO_PROCESS: bool = True
    # Per client address and webhook URL, per minute (in-process limiter).
    WEBHOOK_RATE_LIMIT_PER_MINUTE: int = Field(default=600, ge=1)
    # Calls from Kipps.AI voice agents (api/v1/voice), per client address, per minute.
    VOICE_RATE_LIMIT_PER_MINUTE: int = Field(default=120, ge=1)
    # Default region for phone numbers written without a country code.
    PHONE_DEFAULT_REGION: str = "IN"
    # Outbound provider: "none" stores replies without sending them (staff
    # see them as NOT_SENT); "kipps" uses the documented Kipps.AI API;
    # "console" is a local simulator for demos: nothing leaves the machine.
    MESSAGING_PROVIDER: Literal["none", "kipps", "console"] = "none"
    # Where retailer contacts and sales interest are saved: "kipps" = Kipps CMS.
    CRM_PROVIDER: Literal["none", "kipps"] = "none"
    # Kipps.AI developer API (https://docs.kipps.ai/developer-api):
    # header "Authorization: Api-Key <key>".
    KIPPS_API_BASE_URL: str = "https://backend.kipps.ai"
    KIPPS_API_KEY: SecretStr | None = None
    # `agent_uuid` of KIPPS_POLL_DISTRIBUTOR_ID's WhatsApp agent; also used by kipps-setup.
    KIPPS_WHATSAPP_AGENT_UUID: str | None = None
    KIPPS_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0, le=60)
    # Names of approved WhatsApp templates (Kipps.AI sends templates only).
    # Without them quotations and follow-ups are marked UNSUPPORTED for staff.
    # Their variables are listed in src/services/quotation_texts.py.
    # A template has one fixed language: _EN, _HI and _HINGLISH name the
    # template for retailers with that message language. The name without a
    # suffix is used for a language that has none. Set approved names only.
    KIPPS_QUOTATION_TEMPLATE: str | None = None
    KIPPS_QUOTATION_TEMPLATE_EN: str | None = None
    KIPPS_QUOTATION_TEMPLATE_HI: str | None = None
    KIPPS_QUOTATION_TEMPLATE_HINGLISH: str | None = None
    KIPPS_FOLLOWUP_TEMPLATE: str | None = None
    KIPPS_FOLLOWUP_TEMPLATE_EN: str | None = None
    KIPPS_FOLLOWUP_TEMPLATE_HI: str | None = None
    KIPPS_FOLLOWUP_TEMPLATE_HINGLISH: str | None = None
    # Two variables: retailer name, order number. Sent when staff confirm an order.
    KIPPS_ORDER_CONFIRMED_TEMPLATE: str | None = None
    KIPPS_ORDER_CONFIRMED_TEMPLATE_EN: str | None = None
    KIPPS_ORDER_CONFIRMED_TEMPLATE_HI: str | None = None
    KIPPS_ORDER_CONFIRMED_TEMPLATE_HINGLISH: str | None = None
    # Four variables: retailer name, order number, amount, due date. Sent before and after the due date.
    KIPPS_PAYMENT_REMINDER_TEMPLATE: str | None = None
    KIPPS_PAYMENT_REMINDER_TEMPLATE_EN: str | None = None
    KIPPS_PAYMENT_REMINDER_TEMPLATE_HI: str | None = None
    KIPPS_PAYMENT_REMINDER_TEMPLATE_HINGLISH: str | None = None
    # Three variables: retailer name, what was asked for, numbered distributors.
    # Needed for a WhatsApp number that several distributors share.
    KIPPS_CHOOSE_DISTRIBUTOR_TEMPLATE: str | None = None
    # Reply to a message the AI could not act on, when only templates can be sent:
    # "Namaste {{1}}, ... {{2}} ..." with the retailer's and the distributor's name.
    KIPPS_HELP_TEMPLATE: str | None = None
    KIPPS_HELP_TEMPLATE_EN: str | None = None
    KIPPS_HELP_TEMPLATE_HI: str | None = None
    KIPPS_HELP_TEMPLATE_HINGLISH: str | None = None
    KIPPS_CHOOSE_DISTRIBUTOR_TEMPLATE_EN: str | None = None
    KIPPS_CHOOSE_DISTRIBUTOR_TEMPLATE_HI: str | None = None
    KIPPS_CHOOSE_DISTRIBUTOR_TEMPLATE_HINGLISH: str | None = None
    # Which agent belongs to which distributor is stored in whatsapp_channels
    # (python -m src.cli connect-whatsapp). These two settings are one more
    # link, for a distributor and agent that have no row there.
    KIPPS_POLL_DISTRIBUTOR_ID: UUID | None = None
    KIPPS_POLL_INTERVAL_SECONDS: float = Field(default=5.0, ge=2, le=300)
    # Older messages (first start, long downtime) are recorded, not acted on.
    KIPPS_POLL_MAX_AGE_MINUTES: int = Field(default=60, ge=1, le=60 * 24 * 7)

    # --- quotations ------------------------------------------------------------
    # Defaults; a distributor can override them in its notification settings.
    QUOTATION_VALIDITY_HOURS: int = Field(default=24, ge=1, le=24 * 90)
    # Master switch: False turns follow-ups off for every distributor.
    QUOTATION_FOLLOWUP_ENABLED: bool = True
    QUOTATION_FOLLOWUP_DELAY_MINUTES: int = Field(default=120, ge=1, le=60 * 24 * 30)

    # --- n8n workflow (docs/n8n-integration-plan.md) ------------------------------
    # "backend": quotations and follow-ups are sent by the workers.
    # "n8n": an n8n workflow asks for each step through /api/v1/automation, for
    # every distributor, or only for AUTOMATION_DISTRIBUTOR_ID if that is set.
    # The workers step in if it does not.
    AUTOMATION_MODE: Literal["backend", "n8n"] = "backend"
    AUTOMATION_DISTRIBUTOR_ID: UUID | None = None
    # n8n -> backend: header X-Automation-Key. Opens only /api/v1/automation.
    AUTOMATION_SERVICE_KEY: SecretStr | None = None
    # backend -> n8n: the Webhook node's URL and Header Auth value.
    N8N_WEBHOOK_URL: str | None = None
    N8N_WEBHOOK_SECRET: SecretStr | None = None
    N8N_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0, le=60)
    # How long the workers wait for n8n before acting themselves.
    AUTOMATION_SEND_FALLBACK_SECONDS: int = Field(default=120, ge=10, le=3600)
    AUTOMATION_FOLLOWUP_FALLBACK_MINUTES: int = Field(default=10, ge=1, le=24 * 60)

    def whatsapp_template(self, kind: WhatsAppTemplate, language: str) -> str | None:
        """The template for a NotificationLanguage value, or the one without a language."""
        base = f"KIPPS_{kind}_TEMPLATE"
        return getattr(self, f"{base}_{language}") or getattr(self, base) or None

    def workflow_runs_for(self, distributor_id: UUID) -> bool:
        return self.AUTOMATION_MODE == "n8n" and self.AUTOMATION_DISTRIBUTOR_ID in (None, distributor_id)

    @field_validator("KIPPS_POLL_DISTRIBUTOR_ID", "AUTOMATION_DISTRIBUTOR_ID", mode="before")
    @classmethod
    def _blank_is_unset(cls, value):
        return None if value == "" else value

    @model_validator(mode="after")
    def _messaging_configured(self) -> "Settings":
        if self.MESSAGING_PROVIDER == "kipps" and not self.KIPPS_API_KEY:
            raise ValueError("MESSAGING_PROVIDER=kipps requires KIPPS_API_KEY")
        if self.CRM_PROVIDER == "kipps" and not self.KIPPS_API_KEY:
            raise ValueError("CRM_PROVIDER=kipps requires KIPPS_API_KEY")
        if self.KIPPS_POLL_DISTRIBUTOR_ID and not (self.KIPPS_API_KEY and self.KIPPS_WHATSAPP_AGENT_UUID):
            raise ValueError("KIPPS_POLL_DISTRIBUTOR_ID requires KIPPS_API_KEY and KIPPS_WHATSAPP_AGENT_UUID")
        return self

    @model_validator(mode="after")
    def _automation_configured(self) -> "Settings":
        if self.AUTOMATION_MODE != "n8n":
            return self
        if not (self.N8N_WEBHOOK_URL or "").startswith(("http://", "https://")):
            raise ValueError("AUTOMATION_MODE=n8n requires N8N_WEBHOOK_URL (http or https)")
        for name in ("AUTOMATION_SERVICE_KEY", "N8N_WEBHOOK_SECRET"):
            secret = getattr(self, name)
            if secret is None or len(secret.get_secret_value()) < 32:
                raise ValueError(f"AUTOMATION_MODE=n8n requires {name} with at least 32 characters")
        return self

    @model_validator(mode="after")
    def _ordered_thresholds(self) -> "Settings":
        if self.AI_INTENT_LOW_CONFIDENCE > self.AI_INTENT_HIGH_CONFIDENCE:
            raise ValueError("AI_INTENT_LOW_CONFIDENCE must not exceed AI_INTENT_HIGH_CONFIDENCE")
        if self.AI_PRODUCT_CANDIDATE_THRESHOLD > self.AI_PRODUCT_MATCH_THRESHOLD:
            raise ValueError("AI_PRODUCT_CANDIDATE_THRESHOLD must not exceed AI_PRODUCT_MATCH_THRESHOLD")
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()