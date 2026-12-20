"""Retain the safe reason for a budget rejection with its job."""

from alembic import op

revision = "027"
down_revision = "026"


def upgrade():
    op.execute("ALTER TABLE inferencejob ADD COLUMN cost_reason varchar")


def downgrade():
    op.execute("ALTER TABLE inferencejob DROP COLUMN cost_reason")
