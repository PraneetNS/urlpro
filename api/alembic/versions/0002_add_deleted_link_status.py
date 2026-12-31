"""Add deleted status to links.

Revision ID: 0002_add_deleted_link_status
Revises: 0001_initial_schema
Create Date: 2026-12-31 06:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_add_deleted_link_status"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_links_status", "links", type_="check")
    op.create_check_constraint(
        "ck_links_status",
        "links",
        "status IN ('active', 'dead', 'blocked', 'deleted')",
    )


def downgrade() -> None:
    op.execute("UPDATE links SET status = 'blocked' WHERE status = 'deleted'")
    op.drop_constraint("ck_links_status", "links", type_="check")
    op.create_check_constraint(
        "ck_links_status",
        "links",
        "status IN ('active', 'dead', 'blocked')",
    )
