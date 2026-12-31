from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg://receipts:receipts@localhost:5432/receipts"
    worker_poll_interval_seconds: float = 5.0
    worker_stale_lock_seconds: int = 300
    worker_max_attempts: int = 5
    worker_base_backoff_seconds: int = 30


@lru_cache
def get_worker_settings() -> WorkerSettings:
    return WorkerSettings()
