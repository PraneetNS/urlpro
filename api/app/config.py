from functools import lru_cache
from urllib.parse import urlparse

from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_BLOCKED_SHORTENERS = (
    "bit.ly,t.co,tinyurl.com,goo.gl,ow.ly,is.gd,buff.ly,"
    "rebrand.ly,cutt.ly,rb.gy,shorturl.at,tiny.cc,bl.ink,lnkd.in,short.io"
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg://receipts:receipts@localhost:5432/receipts"
    base_url: str = "http://localhost:8000"
    web_base_url: str = "http://localhost:5173"
    cors_origins: str = "http://localhost:5173"
    own_domains: str = ""
    blocked_shortener_domains: str = DEFAULT_BLOCKED_SHORTENERS
    rate_limit_create_requests: int = 10
    rate_limit_create_window_seconds: int = 60
    trusted_proxies: str = ""
    admin_token: str = ""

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
