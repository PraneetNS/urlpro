"""Let a client repeat a create request safely with an Idempotency-Key header."""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import IdempotencyKey

KEY_LIFETIME = timedelta(hours=24)
MAX_KEY_LENGTH = 200


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def claim_key(
    db: Session, *, scope: str, key: str, endpoint: str, payload: BaseModel
) -> tuple[IdempotencyKey | None, dict[str, Any] | None]:
    """Reserve a key inside the caller's transaction, or return the first response.

    A parallel request with the same key waits on the unique index until the first one
    commits. If the first one fails, its reservation is rolled back and the key stays free.
    """
    if not key.strip() or len(key) > MAX_KEY_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Idempotency-Key must be 1 to {MAX_KEY_LENGTH} characters.",
        )
    db.execute(
        delete(IdempotencyKey).where(IdempotencyKey.created_at < datetime.now(UTC) - KEY_LIFETIME)
    )
    request_hash = _digest(f"{endpoint}\n{payload.model_dump_json()}")
    record = IdempotencyKey(
        scope=scope, key_hash=_digest(key), request_hash=request_hash, created_at=datetime.now(UTC)
    )
    try:
        with db.begin_nested():
            db.add(record)
            db.flush()
        return record, None
    except IntegrityError:
        existing = db.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.scope == scope, IdempotencyKey.key_hash == _digest(key)
            )
        ).scalar_one()
    if existing.request_hash != request_hash:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="This Idempotency-Key was already used for a different request.",
        )
    return None, existing.response
