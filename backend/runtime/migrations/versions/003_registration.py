"""Preserve workspace data but require explicit enrollment before access."""

import sqlalchemy as sa
from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.add_column(
        "workspace", sa.Column("registered_at", sa.BigInteger(), nullable=True)
    )
    # Invalidate previous browser sessions and pending authorization flows.
    op.execute("DELETE FROM browser")


def downgrade():
    op.drop_column("workspace", "registered_at")
