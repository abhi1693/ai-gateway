"""Keep cache administration separate from the routing configuration."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "034"
down_revision = "033"


def upgrade():
    for table in ("accountprofile", "workspace"):
        op.add_column(
            table, sa.Column("cache_config", JSONB, nullable=False, server_default="{}")
        )
        op.add_column(
            table,
            sa.Column(
                "cache_revision", sa.Integer(), nullable=False, server_default="1"
            ),
        )


def downgrade():
    for table in ("accountprofile", "workspace"):
        op.drop_column(table, "cache_revision")
        op.drop_column(table, "cache_config")
