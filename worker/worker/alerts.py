"""Lightweight cooldown-throttled webhook error alerting for the worker."""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import urlsplit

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


def _format_payload(url: str, alert: dict[str, str]) -> bytes:
    """Slack and Discord each want their own field; everything else gets plain JSON."""
    host = (urlsplit(url).hostname or "").lower()
    line = f"[{alert['severity']}] ShortTrace {alert['service']}: {alert['message']}"
    if host == "hooks.slack.com":
        return json.dumps({"text": line}).encode("utf-8")
    if host in ("discord.com", "discordapp.com"):
        # Discord refuses messages over 2,000 characters.
        return json.dumps({"content": line[:1900]}).encode("utf-8")
    return json.dumps(alert).encode("utf-8")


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

        body = _format_payload(
            self.webhook_url,
            {
                "service": self.service,
                "event": event,
                "severity": severity,
                "message": redact_sensitive_text(message),
                "timestamp": datetime.now(UTC).isoformat(),
            },
        )
        try:
            self._post_fn(self.webhook_url, body)
            return True
        except Exception as exc:
            logger.warning("Alert webhook delivery failed for %s: %s", event, exc)
            return False


def _send_test_alert() -> None:
    from worker.config import get_worker_settings

    url = get_worker_settings().alert_webhook_url
    if not url:
        raise SystemExit("ALERT_WEBHOOK_URL is not set.")
    if not AlertNotifier(url).notify("test", "This is a test alert.", severity="info"):
        raise SystemExit("The alert could not be delivered. Check ALERT_WEBHOOK_URL.")
    print("Test alert sent.")


if __name__ == "__main__":
    _send_test_alert()
