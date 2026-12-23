"""Token-private, opt-in Responses API results."""

import sqlalchemy as sa
from alembic import op

revision = "047"
down_revision = "046"


def upgrade():
    op.create_table(
        "storedresponse",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column(
            "owner",
            sa.String,
            sa.ForeignKey("workspace.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_id", sa.String, nullable=False),
        sa.Column("scope", sa.String, nullable=False),
        sa.Column("expires", sa.Float, nullable=False),
        sa.Column("payload", sa.LargeBinary, nullable=False),
    )
    op.create_index("ix_storedresponse_expires", "storedresponse", ["expires"])


def downgrade():
    op.drop_table("storedresponse")
