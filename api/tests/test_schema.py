from alembic.config import Config
from alembic.script import ScriptDirectory

from app.models import Base

EXPECTED_TABLES: dict[str, set[str]] = {
    "links": {
        "id",
        "code",
        "target_url",
        "created_at",
        "status",
        "next_check_at",
        "owner_token_hash",
        "snapshot_skip_reason",
        "consecutive_failures",
        "first_failure_at",
        "owner_id",
        "redirect_type",
        "starts_at",
        "expires_at",
        "max_clicks",
        "click_count",
        "gate_type",
        "gate_hash",
        "disabled_at",
        "destination_changed_at",
        "destination_rev",
        "parent_id",
        "has_routing",
        "domain_id",
        "card_title",
        "card_description",
        "threat_exempt",
    },
    "snapshots": {
        "id",
        "link_id",
        "fetched_at",
        "http_status",
        "final_url",
        "title",
        "paragraphs",
        "content_hash",
        "is_candidate",
        "destination_rev",
    },
    "changes": {
        "id",
        "link_id",
        "from_snapshot",
        "to_snapshot",
        "kind",
        "before_excerpt",
        "after_excerpt",
        "importance",
        "confirmed",
        "dismissed",
        "notice_worthy",
        "destination_rev",
    },
    "net_changes": {
        "id",
        "link_id",
        "from_snapshot",
        "to_snapshot",
        "kind",
        "before_excerpt",
        "after_excerpt",
        "importance",
        "notice_worthy",
        "dismissed",
    },
    "risk_checks": {
        "id",
        "link_id",
        "level",
        "reasons",
        "checked_at",
        "destination_rev",
    },
    "reports": {
        "id",
        "link_id",
        "change_id",
        "reason",
        "created_at",
        "resolved",
    },
    "jobs": {
        "id",
        "type",
        "link_id",
        "status",
        "run_at",
        "attempts",
        "locked_at",
        "last_error",
    },
    "users": {"id", "email", "password_hash", "created_at"},
    "user_sessions": {"id", "user_id", "token_hash", "created_at", "expires_at"},
    "link_edits": {"id", "link_id", "old_url", "new_url", "edited_at"},
    "gate_codes": {"id", "link_id", "code_hash", "created_at", "used_at"},
    "rules": {
        "id",
        "link_id",
        "position",
        "kind",
        "device",
        "os",
        "country",
        "region",
        "language",
        "destination_id",
    },
    "variants": {"id", "link_id", "weight", "destination_id"},
    "click_events": {
        "event_id",
        "link_id",
        "destination_id",
        "occurred_at",
        "kind",
        "country",
        "device",
        "referrer",
        "source",
    },
    "daily_stats": {"link_id", "day", "kind", "dimension", "value", "clicks"},
    "domains": {"id", "user_id", "hostname", "verify_token", "created_at", "verified_at"},
    "api_tokens": {
        "id",
        "user_id",
        "name",
        "token_hash",
        "scopes",
        "created_at",
        "expires_at",
    },
    "idempotency_keys": {"id", "scope", "key_hash", "request_hash", "response", "created_at"},
    "webhooks": {"id", "user_id", "url", "secret", "events", "created_at"},
    "deliveries": {
        "id",
        "webhook_id",
        "event",
        "event_key",
        "payload",
        "status",
        "attempts",
        "next_attempt_at",
        "response_status",
        "last_error",
        "created_at",
    },
    "threat_feeds": {"name", "last_attempt_at", "last_success_at", "last_error", "entry_count"},
    "threat_entries": {"feed", "value_hash"},
    "bio_pages": {"id", "user_id", "slug", "title", "bio", "items", "blocked", "created_at"},
    "password_resets": {"id", "user_id", "token_hash", "expires_at"},
    "attempt_counters": {"key", "window_start", "attempts"},
    "link_watchers": {
        "id",
        "link_id",
        "email",
        "confirm_token_hash",
        "unsubscribe_token",
        "unsubscribe_token_hash",
        "confirmed",
        "unsubscribed_at",
        "created_at",
    },
    "watcher_deliveries": {"id", "watcher_id", "change_id", "sent_at"},
}


def test_models_define_all_spec_tables_and_columns() -> None:
    assert set(Base.metadata.tables.keys()) == set(EXPECTED_TABLES.keys())
    for table_name, expected_cols in EXPECTED_TABLES.items():
        actual_cols = set(Base.metadata.tables[table_name].columns.keys())
        assert actual_cols == expected_cols, (
            f"Table {table_name} column mismatch: expected={expected_cols}, actual={actual_cols}"
        )
    assert "embeddings" not in Base.metadata.tables["snapshots"].columns


def test_alembic_has_single_head_revision() -> None:
    cfg = Config("alembic.ini")
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1
    assert heads[0] == "0016_watch_unsub_token"
    for rev in script.walk_revisions():
        assert len(rev.revision) <= 32, f"Revision ID exceeds VARCHAR(32): {rev.revision}"
