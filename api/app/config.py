from functools import lru_cache
from typing import Literal, Self
from urllib.parse import urlparse

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_BLOCKED_SHORTENERS = (
    "bit.ly,t.co,tinyurl.com,goo.gl,ow.ly,is.gd,buff.ly,"
    "rebrand.ly,cutt.ly,rb.gy,shorturl.at,tiny.cc,bl.ink,lnkd.in,short.io"
)

_WEAK_SECRETS: frozenset[str] = frozenset(
    {
        "",
        "receipts",
        "shorttrace",
        "postgres",
        "password",
        "admin",
        "changeme",
        "secret",
        "test",
        "replace_with_strong_random_password",
        "replace_with_strong_random_admin_token",
    }
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    database_url: str = "postgresql+psycopg://receipts:receipts@localhost:5432/receipts"
    direct_database_url: str = ""
    base_url: str = "http://localhost:8000"
    web_base_url: str = "http://localhost:5173"
    cors_origins: str = "http://localhost:5173"
    own_domains: str = ""
    blocked_shortener_domains: str = DEFAULT_BLOCKED_SHORTENERS
    rate_limit_create_requests: int = 10
    rate_limit_create_window_seconds: int = 60
    rate_limit_report_requests: int = 10
    rate_limit_report_window_seconds: int = 60
    rate_limit_admin_requests: int = 10
    rate_limit_admin_window_seconds: int = 60
    rate_limit_not_found_requests: int = 30
    rate_limit_not_found_window_seconds: int = 60
    trusted_proxies: str = ""
    geoip_db_path: str = ""
    # Any SMTP provider. Without a host, password reset is turned off.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    redis_url: str = ""
    # Only turn edge caching on together with a purge endpoint (Cloudflare's format).
    edge_cache_seconds: int = 0
    edge_purge_url: str = ""
    edge_purge_token: str = ""
    admin_token: str = ""
    removal_contact_email: str = ""
    bot_contact_url: str = ""
    alert_webhook_url: str = ""

    @model_validator(mode="after")
    def _edge_cache_needs_purge(self) -> Self:
        if self.edge_cache_seconds and not (self.edge_purge_url and self.edge_purge_token):
            raise ValueError("EDGE_CACHE_SECONDS needs EDGE_PURGE_URL and EDGE_PURGE_TOKEN.")
        return self

    @model_validator(mode="after")
    def _smtp_is_complete(self) -> Self:
        if self.smtp_host and "@" not in self.smtp_from:
            raise ValueError("SMTP_FROM must be an email address when SMTP_HOST is set.")
        if bool(self.smtp_username) != bool(self.smtp_password):
            raise ValueError("Set both SMTP_USERNAME and SMTP_PASSWORD, or neither.")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def own_domain_set(self) -> set[str]:
        domains = {d.strip().lower().rstrip(".") for d in self.own_domains.split(",") if d.strip()}
        parsed = urlparse(self.base_url)
        if parsed.hostname:
            domains.add(parsed.hostname.lower().rstrip("."))
        return domains

    @property
    def blocked_shortener_set(self) -> set[str]:
        return {
            d.strip().lower().rstrip(".")
            for d in self.blocked_shortener_domains.split(",")
            if d.strip()
        }

    @property
    def trusted_proxy_list(self) -> list[str]:
        return [p.strip() for p in self.trusted_proxies.split(",") if p.strip()]

    def validate_production_config(self) -> None:
        """Refuse to start in production without real secrets and contacts."""
        if self.app_env.strip().lower() != "production":
            return

        errors: list[str] = []
        parsed_db = urlparse(self.database_url)
        db_pw = (parsed_db.password or "").strip()
        if db_pw.lower() in _WEAK_SECRETS or len(db_pw) < 12:
            errors.append(
                "DATABASE_URL must use a strong non-default password (>= 12 chars) in production."
            )

        token = self.admin_token.strip()
        if token.lower() in _WEAK_SECRETS or len(token) < 16:
            errors.append("ADMIN_TOKEN must be a strong non-default secret (>= 16 chars).")

        if not self.trusted_proxy_list:
            errors.append("TRUSTED_PROXIES must be configured in production.")

        if not self.removal_contact_email.strip() or ".invalid" in self.removal_contact_email:
            errors.append("REMOVAL_CONTACT_EMAIL must be set to a real address in production.")

        if self.bot_contact_url and ".invalid" in self.bot_contact_url.lower():
            errors.append("BOT_CONTACT_URL must not use a .invalid address in production.")

        if self.smtp_host and self.smtp_security == "none":
            errors.append("SMTP_SECURITY must be starttls or tls in production.")

        if errors:
            raise ValueError("Invalid production configuration: " + " ".join(errors))


@lru_cache
def get_settings() -> Settings:
    return Settings()
