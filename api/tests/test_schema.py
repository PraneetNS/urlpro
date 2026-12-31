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
    assert heads[0] == "0008_net_changes_and_notice"
    for rev in script.walk_revisions():
        assert len(rev.revision) <= 32, f"Revision ID exceeds VARCHAR(32): {rev.revision}"
