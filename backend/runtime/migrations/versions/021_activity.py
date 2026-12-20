"""Rebuild derived hourly summaries with per-model and per-token activity."""

from alembic import op

revision = "021"
down_revision = "020"


def upgrade():
    # The journal remains authoritative and serves reads during the rebuild.
    op.execute(
        "UPDATE monitorhour SET data = NULL, refreshed = NULL WHERE data IS NOT NULL"
    )


def downgrade():
    op.execute(
        "UPDATE monitorhour SET data = NULL, refreshed = NULL WHERE data IS NOT NULL"
    )
