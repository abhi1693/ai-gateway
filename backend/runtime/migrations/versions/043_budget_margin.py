"""Configure the provider count safety margin per budget."""

import sqlalchemy as sa
from alembic import op

revision = "043"
down_revision = "042"


def upgrade():
    op.add_column(
        "costbudget",
        sa.Column(
            "safety_margin_pct", sa.Integer(), nullable=False, server_default="10"
        ),
    )


def downgrade():
    op.drop_column("costbudget", "safety_margin_pct")
