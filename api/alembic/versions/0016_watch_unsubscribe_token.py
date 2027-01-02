"""Keep the unsubscribe token so that every alert email can carry its unsubscribe link.

Revision ID: 0016_watch_unsub_token
Revises: 0015_link_watchers
Create Date: 2027-01-02 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_watch_unsub_token"
down_revision: str | Sequence[str] | None = "0015_link_watchers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "link_watchers", sa.Column("unsubscribe_token", sa.String(length=64), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("link_watchers", "unsubscribe_token")
