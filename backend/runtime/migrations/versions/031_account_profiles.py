"""Store explicitly saved display names independently of browser lifetimes."""

import sqlalchemy as sa
from alembic import op

revision = "031"
down_revision = "030"


def upgrade():
    # Previously, labels were explicitly private to one browser sign-in. Only a
    # new save publishes a preference to other sign-ins for the same identity.
    op.create_table(
        "accountprofile",
        sa.Column("identity", sa.String(), primary_key=True),
        sa.Column("label", sa.String(50), nullable=True),
    )


def downgrade():
    op.drop_table("accountprofile")
