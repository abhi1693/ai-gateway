"""Short-lived ownership of a rotating provider credential."""

import sqlalchemy as sa
from alembic import op

revision = "013"
down_revision = "012"


def upgrade():
    op.create_table(
        "oauthrefresh",
        sa.Column(
            "owner", sa.String, sa.ForeignKey("workspace.id", ondelete="CASCADE")
        ),
        sa.Column("name", sa.String),
        sa.Column("ticket", sa.String, nullable=False),
        sa.Column("expires", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("owner", "name"),
    )


def downgrade():
    op.drop_table("oauthrefresh")
