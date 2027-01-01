"""Redis: a short-lived cache for plain redirects, and the click event stream.

Redis is optional. Every failure here is swallowed quickly, so redirects fall back to
PostgreSQL and never wait for the cache or the stream.
"""

import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass

import redis

from app.alerts import AlertNotifier
from app.config import Settings

logger = logging.getLogger("receipts.api.cache")

EVENT_STREAM = "receipts:clicks"
MAX_STREAM_LENGTH = 1_000_000
TIMEOUT_SECONDS = 0.1
RETRY_AFTER_SECONDS = 2.0
# Also bounds how long an entry can outlive a purge that could not reach Redis.
CACHE_TTL_SECONDS = 30
_GENERATION_TTL_SECONDS = 3600

# Store only if nothing was purged since the reader looked, so a slow reader cannot put
# back what an edit or kill has just removed.
_STORE_SCRIPT = """
if (redis.call('GET', KEYS[2]) or '') == ARGV[1] then
  redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
end
"""


@dataclass(frozen=True)
class CachedRedirect:
    link_id: int
    url: str
    redirect_type: int


@dataclass(frozen=True)
class Lookup:
    entry: CachedRedirect | None
    generation: str | None  # None when Redis could not be asked


class HotCache:
    def __init__(
        self,
        cfg: Settings,
        alerts: AlertNotifier,
        *,
        post_fn: Callable[[str, bytes, dict[str, str]], None] | None = None,
    ) -> None:
        self._redis = (
            redis.Redis.from_url(
                cfg.redis_url,
                socket_timeout=TIMEOUT_SECONDS,
                socket_connect_timeout=TIMEOUT_SECONDS,
                decode_responses=True,
            )
            if cfg.redis_url
            else None
        )
        self._cfg = cfg
        self._alerts = alerts
        self._post = post_fn or _post
        self._down_until = 0.0
        self._unpurged: set[str] = set()
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self._redis is not None

    def edge_headers(self) -> dict[str, str]:
        """Let a CDN keep plain redirects, but only if we can also purge them."""
        if not self._cfg.edge_cache_seconds:
            return {}
        return {"CDN-Cache-Control": f"public, max-age={self._cfg.edge_cache_seconds}"}

    def lookup(self, code: str) -> Lookup:
        if self._redis is None or time.monotonic() < self._down_until:
            return Lookup(None, None)
        try:
            self._finish_purges()
            raw, generation = self._redis.mget(_entry_key(code), _generation_key(code))
        except redis.RedisError as exc:
            self._mark_down(exc)
            return Lookup(None, None)
        return Lookup(CachedRedirect(**json.loads(raw)) if raw else None, generation or "")

    def store(self, code: str, entry: CachedRedirect, generation: str | None) -> None:
        if self._redis is None or generation is None:
            return
        try:
            self._redis.eval(
                _STORE_SCRIPT,
                2,
                _entry_key(code),
                _generation_key(code),
                generation,
                json.dumps(asdict(entry)),
                CACHE_TTL_SECONDS,
            )
        except redis.RedisError as exc:
            self._mark_down(exc)

    def purge(self, code: str) -> None:
        """Forget a link everywhere. Call after the change is committed."""
        if self._redis is not None:
            try:
                # Always tried, even while Redis looks down: a kill must not wait.
                self._purge_redis(code)
            except redis.RedisError as exc:
                with self._lock:
                    self._unpurged.add(code)
                self._mark_down(exc)
        if self._cfg.edge_cache_seconds:
            self._purge_edge(code)

    def record_click(self, event: dict[str, str]) -> None:
        if self._redis is None or time.monotonic() < self._down_until:
            return
        try:
            self._redis.xadd(EVENT_STREAM, event, maxlen=MAX_STREAM_LENGTH, approximate=True)
        except redis.RedisError as exc:
            self._mark_down(exc)

    def wake_worker(self) -> None:
        """Signal a sleeping background worker via Redis without waking Postgres."""
        if self._redis is None or time.monotonic() < self._down_until:
            return
        try:
            self._redis.rpush("receipts:jobs:wake", "1")
            self._redis.ltrim("receipts:jobs:wake", -16, -1)
        except redis.RedisError as exc:
            self._mark_down(exc)

    def _purge_redis(self, code: str) -> None:
        pipe = self._redis.pipeline(transaction=True)
        pipe.incr(_generation_key(code))
        pipe.expire(_generation_key(code), _GENERATION_TTL_SECONDS)
        pipe.delete(_entry_key(code))
        pipe.execute()

    def _finish_purges(self) -> None:
        """Purges that failed while Redis was away run before anything is read from it."""
        while self._unpurged:
            with self._lock:
                code = next(iter(self._unpurged), None)
            if code is None:
                return
            self._purge_redis(code)
            with self._lock:
                self._unpurged.discard(code)

    def _purge_edge(self, code: str) -> None:
        # Keys of links on custom domains already start with their host.
        base = f"https://{code}" if "/" in code else f"{self._cfg.base_url.rstrip('/')}/{code}"
        body = json.dumps({"files": [base, f"{base}?s=qr"]}).encode()
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._cfg.edge_purge_token}",
        }
        for attempt in range(3):
            try:
                self._post(self._cfg.edge_purge_url, body, headers)
                return
            except OSError as exc:
                logger.warning("Edge purge attempt %s failed for %s: %s", attempt + 1, code, exc)
        self._alerts.notify("edge_purge_failed", f"Edge purge failed for link {code}.")

    def _mark_down(self, exc: Exception) -> None:
        self._down_until = time.monotonic() + RETRY_AFTER_SECONDS
        logger.warning("Redis is unavailable: %s", exc)
        self._alerts.notify("redis_unavailable", "Redis is unavailable; using PostgreSQL only.")


def _entry_key(code: str) -> str:
    return f"receipts:hot:{code}"


def _generation_key(code: str) -> str:
    return f"receipts:gen:{code}"


def _post(url: str, body: bytes, headers: dict[str, str]) -> None:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=5.0):
        pass
