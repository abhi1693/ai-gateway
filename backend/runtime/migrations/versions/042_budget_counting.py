"""Select input token counting independently for each budget."""

import sqlalchemy as sa
from alembic import op

revision = "042"
down_revision = "041"


def upgrade():
    op.add_column(
        "costbudget",
        sa.Column(
            "token_counting", sa.String(), nullable=False, server_default="estimated"
        ),
    )


def downgrade():
    op.drop_column("costbudget", "token_counting")
