"""Purge cached redirects after a check may have changed what visitors should see.

Keys and the edge request match api/app/hot_cache.py.
"""

from __future__ import annotations

import json
import logging
import urllib.request

import redis
from sqlalchemy import text
from sqlalchemy.engine import Engine

from worker.alerts import AlertNotifier
from worker.config import WorkerSettings

logger = logging.getLogger("receipts.worker.cache")

_GENERATION_TTL_SECONDS = 3600


class CachePurger:
    def __init__(self, cfg: WorkerSettings, alerts: AlertNotifier) -> None:
        self._cfg = cfg
        self._alerts = alerts
        self._redis = (
            redis.Redis.from_url(cfg.redis_url, socket_timeout=2) if cfg.redis_url else None
        )

    def purge_link(self, engine: Engine, link_id: int) -> None:
        if self._redis is None and not self._cfg.edge_cache_seconds:
            return
        with engine.connect() as conn:
            code = conn.execute(
                text(
                    "SELECT COALESCE(d.hostname || '/', '') || l.code FROM links l "
                    "LEFT JOIN domains d ON d.id = l.domain_id "
                    "WHERE l.id = :id AND l.parent_id IS NULL"
                ),
                {"id": link_id},
            ).scalar_one_or_none()
        if code is not None:
            self.purge(code)

    def purge(self, code: str) -> None:
        if self._redis is not None:
            try:
                pipe = self._redis.pipeline(transaction=True)
                pipe.incr(f"receipts:gen:{code}")
                pipe.expire(f"receipts:gen:{code}", _GENERATION_TTL_SECONDS)
                pipe.delete(f"receipts:hot:{code}")
                pipe.execute()
            except redis.RedisError as exc:
                # The entry expires by itself within seconds.
                logger.warning("Could not purge %s from Redis: %s", code, exc)
        if self._cfg.edge_cache_seconds:
            self._purge_edge(code)

    def _purge_edge(self, code: str) -> None:
        base = f"https://{code}" if "/" in code else f"{self._cfg.base_url.rstrip('/')}/{code}"
        request = urllib.request.Request(
            self._cfg.edge_purge_url,
            data=json.dumps({"files": [base, f"{base}?s=qr"]}).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._cfg.edge_purge_token}",
            },
            method="POST",
        )
        for _attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=5.0):
                    return
            except OSError as exc:
                logger.warning("Edge purge failed for %s: %s", code, exc)
        self._alerts.notify("edge_purge_failed", f"Edge purge failed for link {code}.")
