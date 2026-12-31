"""Lightweight cooldown-throttled webhook error alerting for the worker."""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime

from worker.logging_utils import redact_sensitive_text

logger = logging.getLogger("receipts.worker.alerts")


def _default_post(url: str, payload: bytes) -> None:
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=3.0):
        pass


class AlertNotifier:
    def __init__(
        self,
        webhook_url: str = "",
        *,
        service: str = "worker",
        cooldown_seconds: float = 60.0,
        post_fn: Callable[[str, bytes], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.webhook_url = webhook_url.strip()
        self.service = service
        self.cooldown_seconds = cooldown_seconds
        self._post_fn = post_fn or _default_post
        self._clock = clock
        self._last_sent: dict[str, float] = {}
        self._lock = threading.Lock()

    def notify(self, event: str, message: str, *, severity: str = "error") -> bool:
        if not self.webhook_url:
            return False

        now = self._clock()
        with self._lock:
            prev = self._last_sent.get(event)
            if prev is not None and (now - prev) < self.cooldown_seconds:
                return False
            self._last_sent[event] = now

        body = json.dumps(
            {
                "service": self.service,
                "event": event,
                "severity": severity,
                "message": redact_sensitive_text(message),
                "timestamp": datetime.now(UTC).isoformat(),
            }
        ).encode("utf-8")
        try:
            self._post_fn(self.webhook_url, body)
            return True
        except Exception as exc:
            logger.warning("Alert webhook delivery failed for %s: %s", event, exc)
            return False
