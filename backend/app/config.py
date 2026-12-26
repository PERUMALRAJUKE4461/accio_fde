"""Application settings, loaded only from environment variables (and an optional .env file).

Single responsibility: one typed place for configuration. Secrets use SecretStr so
they never appear in repr()/logs by accident; call .get_secret_value() at the point of use.
"""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Default location of the built frontend when running from a source checkout.
# In Docker this is overridden with FRONTEND_DIST_DIR=/app/static.
_REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Local docker-compose default; not a secret (only works against the local container).
    database_url: str = "postgresql+asyncpg://ndr:ndr@localhost:5432/ndr"

    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: SecretStr | None = None
    tms_rate_limit_per_min: int = 30

    # LLM NLU fallback (M4B). Any OpenAI-compatible /chat/completions endpoint. It is only asked
    # when the rules are unsure, and only ever sees masked text (app.safety.pii).
    llm_enabled: bool = True
    llm_provider: str = ""  # informational only (e.g. "openai", "groq"); the protocol is OpenAI-compatible
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: SecretStr | None = None
    llm_model: str = ""
    llm_timeout_s: float = 8.0
    llm_price_in_usd_per_mtok: float = 0.15
    llm_price_out_usd_per_mtok: float = 0.60
    usd_inr: float = 85.0  # assumed exchange rate for cost reporting (₹ per US$)
    llm_daily_budget_inr: float = 300.0

    # Synchronous budgets and abuse limits for the HTTP entry points.
    # handle() calls running at once (each holds 2 DB connections); keep 2x this under the pool
    # size (db.py: 5 + 5 overflow). Extra customers queue for a slot inside their sync budget.
    max_concurrent_conversations: int = 4
    eval_sync_budget_s: float = 25.0
    eval_rate_limit_per_min: int = 120
    chat_rate_limit_per_min: int = 30

    # Quiet hours (IST, 24 h clock): background openings/reminders wait; the eval path never does.
    quiet_hours_start: int = 21
    quiet_hours_end: int = 8
    openings_interval_s: int = 15
    reminder_job_interval_s: int = 60

    # Graders' eval endpoints are only mounted when this is explicitly true.
    enable_eval_hooks: bool = False

    ops_password: SecretStr | None = None
    # Signs the ops console session cookie (itsdangerous). Without it, cookie login is off and
    # only HTTP Basic works (fail closed).
    app_secret_key: SecretStr | None = None
    ops_session_hours: int = 12
    # Public "Try as a customer" entry (POST /api/demo/start): off unless explicitly enabled.
    enable_demo: bool = False
    demo_per_ip_per_hour: int = 5
    demo_max_per_day: int = 200
    app_base_url: str = "http://localhost:8000"
    app_version: str = "0.1.0"

    # PII at rest (M3). Fernet key(s), comma-separated: the FIRST encrypts, all decrypt (rotation).
    app_encryption_key: SecretStr | None = None
    phone_hash_pepper: SecretStr | None = None

    reminder_after_minutes: int = 30
    # Background jobs. Default on (prod); tests set ENABLE_SCHEDULER=false.
    enable_scheduler: bool = True
    poll_interval_seconds: int = 120
    poll_max_pages: int = 50
    # Cap new NDRs per sweep so the demo doesn't spawn 2,000 conversations (LLM cost, noisy console).
    poll_max_new_per_sweep: int = 25
    # Backlog guard: with this many OPEN conversations for a tenant, a sweep only reads page 1 (a
    # freshness check) and ingests nothing. Without it, 2,000 already-ingested NDRs cost ~40 list
    # calls per sweep on a 30 calls/min key, starving live conversations and the demo.
    poll_max_open_conversations: int = 60
    # Optional comma-separated brand allowlist for polling, e.g. "boAt,Plum". Empty = all brands.
    pilot_brands: str = ""
    # Outbox (M5): after this many attempts a write is abandoned and the conversation goes to ops.
    write_max_attempts: int = 8
    log_level: str = "INFO"

    frontend_dist_dir: Path = _REPO_ROOT / "frontend" / "dist"

    @field_validator("database_url")
    @classmethod
    def _use_asyncpg_driver(cls, v: str) -> str:
        # Neon / Railway hand out "postgres://" or "postgresql://" URLs; SQLAlchemy async
        # needs the explicit asyncpg driver. asyncpg also rejects libpq's "sslmode=",
        # so translate it to asyncpg's "ssl=".
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                v = "postgresql+asyncpg://" + v[len(prefix) :]
        v = v.replace("sslmode=", "ssl=")
        # channel_binding is a libpq-only option Neon adds; asyncpg errors on it.
        v = v.replace("&channel_binding=require", "").replace("?channel_binding=require&", "?")
        return v

    @property
    def pilot_brand_set(self) -> set[str] | None:
        brands = {b.strip() for b in self.pilot_brands.split(",") if b.strip()}
        return brands or None


@lru_cache
def get_settings() -> Settings:
    # Cached so env is parsed once; tests call get_settings.cache_clear() after changing env.
    return Settings()
