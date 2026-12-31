"""Structured JSON logging with strict token and credential redaction."""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime

_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(owner_token|admin_token|x-owner-token|authorization|password|passwd|"
    r"api_key|apikey|access_token|refresh_token|id_token|token|secret|auth)"
    r"(\s*[:=]\s*[\"']?)([^\"'\s&,;}\]]+)"
)
_URL_CREDS_RE = re.compile(r"(?i)(https?|postgresql(?:\+\w+)?)://([^:@\s/]+):([^@\s/]+)@")


def redact_sensitive_text(text: str) -> str:
    """Remove bearer tokens, owner/admin tokens, URL credentials, and query secrets."""
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", text)
    cleaned = _URL_CREDS_RE.sub(r"\1://[REDACTED]:[REDACTED]@", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1\2[REDACTED]", cleaned)
    return cleaned


class JsonLogFormatter(logging.Formatter):
    def __init__(self, service: str = "api") -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "service": self.service,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
        }
        for key in ("method", "path", "status_code", "duration_ms", "client_ip", "job_id"):
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = redact_sensitive_text(str(val)) if isinstance(val, str) else val
        if record.exc_info and record.exc_info[1] is not None:
            payload["error_type"] = type(record.exc_info[1]).__name__
            payload["error"] = redact_sensitive_text(str(record.exc_info[1]))
        return json.dumps(payload, ensure_ascii=False)


def configure_structured_logging(service: str = "api", level: int = logging.INFO) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter(service=service))
    root.handlers = [handler]
