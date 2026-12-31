from functools import lru_cache
from urllib.parse import urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict

_WEAK_SECRETS: frozenset[str] = frozenset(
    {
        "",
        "receipts",
        "postgres",
        "password",
        "admin",
        "changeme",
        "secret",
        "test",
        "replace_with_strong_random_password",
    }
)


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    database_url: str = "postgresql+psycopg://receipts:receipts@localhost:5432/receipts"
    worker_poll_interval_seconds: float = 5.0
    worker_stale_lock_seconds: int = 300
    worker_max_attempts: int = 5
    worker_base_backoff_seconds: int = 30
    bot_contact_url: str = ""
    alert_webhook_url: str = ""

    def validate_production_config(self) -> None:
        """Refuse to start worker in production without real DB password and bot address."""
        if self.app_env.strip().lower() != "production":
            return

        errors: list[str] = []
        parsed_db = urlparse(self.database_url)
        db_pw = (parsed_db.password or "").strip()
        if db_pw.lower() in _WEAK_SECRETS or len(db_pw) < 12:
            errors.append(
                "DATABASE_URL must use a strong non-default password (>= 12 chars) in production."
            )

        bot_url = self.bot_contact_url.strip()
        if not bot_url or ".invalid" in bot_url.lower():
            errors.append(
                "BOT_CONTACT_URL must be set to a real URL/email (not .invalid) in production."
            )

        if errors:
            raise ValueError("Invalid production worker configuration: " + " ".join(errors))


@lru_cache
def get_worker_settings() -> WorkerSettings:
    return WorkerSettings()
