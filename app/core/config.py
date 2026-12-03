"""
Application configuration loaded from environment variables.

All settings are read via :class:`pydantic_settings.BaseSettings`.
Sensitive values (tokens, API keys, DB passwords) are never logged.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AnyUrl, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central settings object for the ushnotice service.

    Values are sourced from environment variables.  An ``.env`` file in the
    project root is loaded automatically when ``python-dotenv`` is installed.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Application ───────────────────────────────────────────────────────────
    APP_NAME: str = "ushnotice"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False
    ENVIRONMENT: Literal["local", "staging", "production"] = "local"
    LOG_LEVEL: str = "INFO"
    TIMEZONE: str = "Asia/Kuwait"

    # ── Database (PostgreSQL async) ───────────────────────────────────────────
    DATABASE_URL: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/ushnotice",
        description="Async SQLAlchemy connection string.",
    )
    DATABASE_POOL_SIZE: int = 10
    DATABASE_MAX_OVERFLOW: int = 20
    DATABASE_POOL_TIMEOUT: int = 30

    # ── Security ──────────────────────────────────────────────────────────────
    USHSPA_TOKEN: SecretStr = Field(
        description="Inter-service application token. NEVER log this value.",
    )

    # ── API Gateway ───────────────────────────────────────────────────────────
    API_GATEWAY_BASE_URL: str = "http://api.ushspa.local"
    USHAUTH_BASE_PATH: str = "/uauth"
    USHBOOKNPAY_BASE_PATH: str = "/booknpay"
    USHNOTICE_BASE_PATH: str = "/unotice"
    GATEWAY_TIMEOUT: float = 10.0

    # ushanr — called directly (not through gateway) for internal invoice endpoints
    USHANR_BASE_URL: str = Field(
        default="http://ushanr:8007",
        description="Direct base URL of the ushanr accounting service.",
    )
    USHANR_INTERNAL_API_KEY: str = Field(
        default="",
        description="Shared secret sent as X-Internal-Key to ushanr internal endpoints.",
    )

    # Public-facing base URL for shop order tracking pages sent to customers.
    # Format: https://ushspa.co/order-tracking  (no trailing slash)
    # The full tracking link will be: {USH_ORDER_TRACKING_BASE_URL}/{public_token}
    USH_ORDER_TRACKING_BASE_URL: str = ""

    # Public-facing base URL for gift voucher pages sent to customers.
    # Format: https://ushspa.co/gift  (no trailing slash)
    # The full gift voucher link will be: {USH_GIFT_VOUCHER_BASE_URL}/{public_token}
    USH_GIFT_VOUCHER_BASE_URL: str = "https://ushwellness.com/gift"

    # Header image for WhatsApp gift voucher notification template
    USH_GIFT_VOUCHER_HEADER_IMAGE: str = "https://ushwellness.com/images/ush_banner.jpg"

    # ── ushanr accounting entity UUIDs ────────────────────────────────────────
    # Set these to the actual UUIDs from your ushanr database.
    # Required for invoice generation to work.
    USHANR_COMPANY_ID: str = Field(
        default="",
        description="UUID of the USHSPA company record in ushanr.",
    )
    USHANR_AR_JOURNAL_ID: str = Field(
        default="",
        description="UUID of the Accounts Receivable journal in ushanr.",
    )
    USHANR_REVENUE_ACCOUNT_ID: str = Field(
        default="",
        description="UUID of the primary service revenue account in ushanr.",
    )
    USHANR_ADDON_ACCOUNT_ID: str = Field(
        default="",
        description="UUID of the add-ons revenue account (falls back to USHANR_REVENUE_ACCOUNT_ID).",
    )

    # ── AWS ───────────────────────────────────────────────────────────────────
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: SecretStr = SecretStr("")
    AWS_REGION: str = "ap-south-1"
    AWS_SESSION_TOKEN: str = ""

    # SQS
    AWS_SQS_NOTIFICATION_QUEUE_URL: str = ""
    AWS_SQS_QUEUE_URL: str = ""
    AWS_SQS_URL: str = ""
    AWS_SQS_NOTIFICATION_DLQ_URL: str = ""
    AWS_ENDPOINT_URL: str = ""

    # SQS consumer tuning
    SQS_MAX_MESSAGES: int = Field(default=10, ge=1, le=10)
    SQS_WAIT_TIME_SECONDS: int = Field(default=20, ge=1, le=20)
    SQS_VISIBILITY_TIMEOUT: int = Field(default=60, ge=30, le=3600)
    SQS_MAX_CONCURRENCY: int = Field(default=5, ge=1, le=20)
    SQS_MAX_RETRIES: int = Field(default=3, ge=0)

    # ── SMS Provider (KWT SMS) ────────────────────────────────────────────────
    KWTSMS_USERNAME: str = ""
    KWTSMS_PASSWORD: SecretStr = SecretStr("")
    KWTSMS_SENDER: str = ""
    KWTSMS_SENDER_ID: str = ""
    KWTSMS_TEST_MODE: bool = False  # set True in non-prod to avoid charging credits

    # SMS Provider (Twilio — fallback)
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: SecretStr = SecretStr("")
    TWILIO_SMS_FROM: str = ""

    # Active SMS provider name
    SMS_PROVIDER: Literal["kwtsms", "twilio", "stub"] = "kwtsms"

    # ── WhatsApp Provider (Meta Cloud API) ────────────────────────────────────
    META_WA_BUSINESS_ACCOUNT_ID: str = ""
    META_WA_MESSAGING_ACCOUNT_ID: str = ""
    META_WA_PHONE_NUMBER: str = ""
    META_WA_PHONE_NUMBER_ID: str = ""
    META_WA_ACCESS_TOKEN: SecretStr = SecretStr("")
    META_WA_API_VERSION: str = "v20.0"
    META_WA_VERIFY_TOKEN: SecretStr = Field(
        default=SecretStr(""),
        description="Verify token for Meta WhatsApp webhook challenge verification.",
    )
    META_WA_APP_SECRET: SecretStr = Field(
        default=SecretStr(""),
        description="Meta App Secret for HMAC-SHA256 signature verification of webhook notifications.",
    )

    # Active WhatsApp provider name
    WHATSAPP_PROVIDER: Literal["meta", "stub"] = "meta"

    # ── Email Provider (SMTP / Gmail) ─────────────────────────────────────────
    EMAIL_ENABLED: bool = True
    SKIP_SENDING_EMIAL: bool = Field(
        default=False,
        description="Skip sending email notifications across all events if True.",
    )
    SKIP_SENDING_EMAIL: bool = Field(
        default=False,
        description="Alias for SKIP_SENDING_EMIAL to support standard spelling.",
    )

    @property
    def skip_sending_email(self) -> bool:
        """Return True if email sending should be skipped across all events."""
        return bool(self.SKIP_SENDING_EMIAL or self.SKIP_SENDING_EMAIL or not self.EMAIL_ENABLED)

    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: SecretStr = SecretStr("")
    EMAIL_FROM_ADDRESS: str = ""
    EMAIL_FROM_NAME: str = "USH SPA"
    SMTP_USE_TLS: bool = True
    SMTP_TIMEOUT: float = 30.0

    # Backwards compatibility fields for legacy GMAIL_* config
    GMAIL_SMTP_HOST: str = ""
    GMAIL_SMTP_PORT: int = 587
    GMAIL_USERNAME: str = ""
    GMAIL_APP_PASSWORD: SecretStr = SecretStr("")
    GMAIL_FROM_NAME: str = ""
    GMAIL_FROM_ADDRESS: str = ""

    # Active email provider name
    EMAIL_PROVIDER: Literal["smtp", "gmail", "stub"] = "smtp"

    # ── Notification behaviour ────────────────────────────────────────────────
    NOTIFICATION_CHANNEL: Literal["auto", "sms", "whatsapp"] = Field(
        default="auto",
        description=(
            "Global mobile notification channel override. "
            "'sms' routes all SMS/WhatsApp notifications through SMS; "
            "'whatsapp' routes all SMS/WhatsApp notifications through WhatsApp; "
            "'auto' uses each handler's configured channel."
        ),
    )
    DEFAULT_LANGUAGE: Literal["en", "ar"] = "ar"
    NOTIFICATION_MAX_RETRIES: int = 3
    NOTIFICATION_RETRY_BASE_DELAY: float = 2.0  # seconds (exponential base)
    NOTIFICATION_RETRY_MAX_DELAY: float = 60.0

    @field_validator("NOTIFICATION_CHANNEL", mode="before")
    @classmethod
    def normalise_notification_channel(cls, v: object) -> str:
        if v is None:
            return "auto"
        cleaned = str(v).split("#")[0].strip().lower()
        return cleaned or "auto"

    # ─── Validators ──────────────────────────────────────────────────────────

    @field_validator("DATABASE_URL")
    @classmethod
    def validate_database_url(cls, v: str) -> str:
        """Ensure the DATABASE_URL uses asyncpg and resolves host.docker.internal vs localhost."""
        if "postgresql://" in v and "asyncpg" not in v:
            v = v.replace("postgresql://", "postgresql+asyncpg://", 1)
        elif v.startswith("postgresql+psycopg2://"):
            v = v.replace("postgresql+psycopg2://", "postgresql+asyncpg://", 1)

        import os
        is_container = os.path.exists("/.dockerenv") or bool(os.environ.get("IN_DOCKER"))

        if is_container:
            if "@localhost:" in v or "@127.0.0.1:" in v:
                try:
                    import socket
                    socket.gethostbyname("host.docker.internal")
                    v = v.replace("@localhost:", "@host.docker.internal:").replace("@127.0.0.1:", "@host.docker.internal:")
                except Exception:
                    pass
        else:
            if "host.docker.internal" in v:
                try:
                    import socket
                    socket.gethostbyname("host.docker.internal")
                except Exception:
                    v = v.replace("host.docker.internal", "localhost")
        return v

    @model_validator(mode="after")
    def validate_sqs_urls(self) -> "Settings":
        if not self.AWS_SQS_NOTIFICATION_QUEUE_URL:
            self.AWS_SQS_NOTIFICATION_QUEUE_URL = self.AWS_SQS_QUEUE_URL or self.AWS_SQS_URL
        return self

    # ── Derived helpers ───────────────────────────────────────────────────────

    @property
    def effective_kwtsms_sender_id(self) -> str:
        """Return the configured KWT SMS sender ID."""
        return self.KWTSMS_SENDER or self.KWTSMS_SENDER_ID or "USHSPA"

    @property
    def effective_smtp_host(self) -> str:
        """Return the configured SMTP host, falling back to legacy GMAIL_SMTP_HOST."""
        return self.SMTP_HOST or self.GMAIL_SMTP_HOST or "smtp.gmail.com"

    @property
    def effective_smtp_port(self) -> int:
        """Return the configured SMTP port."""
        return self.SMTP_PORT or self.GMAIL_SMTP_PORT or 587

    @property
    def effective_smtp_username(self) -> str:
        """Return the configured SMTP username."""
        return self.SMTP_USERNAME or self.GMAIL_USERNAME or ""

    @property
    def effective_smtp_password(self) -> str:
        """Return the configured SMTP password."""
        val = self.SMTP_PASSWORD.get_secret_value()
        if val:
            return val
        return self.GMAIL_APP_PASSWORD.get_secret_value()

    @property
    def effective_email_from_name(self) -> str:
        """Return the configured sender name for outgoing emails."""
        return self.EMAIL_FROM_NAME or self.GMAIL_FROM_NAME or "USH SPA"

    @property
    def effective_email_from_address(self) -> str:
        """Return the configured sender email address."""
        return self.EMAIL_FROM_ADDRESS or self.GMAIL_FROM_ADDRESS or self.effective_smtp_username

    @property
    def ushauth_base_url(self) -> str:
        """Full base URL for the ushauth service through the API gateway."""
        return f"{self.API_GATEWAY_BASE_URL.rstrip('/')}{self.USHAUTH_BASE_PATH}"

    @property
    def ushbooknpay_base_url(self) -> str:
        """Full base URL for the ushbooknpay service through the API gateway."""
        return f"{self.API_GATEWAY_BASE_URL.rstrip('/')}{self.USHBOOKNPAY_BASE_PATH}"

    @property
    def is_production(self) -> bool:
        """True when running in the production environment."""
        return self.ENVIRONMENT == "production"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached application settings singleton.

    Use :func:`get_settings` everywhere rather than importing ``Settings``
    directly so the cache can be invalidated in tests by calling
    ``get_settings.cache_clear()``.
    """
    return Settings()
