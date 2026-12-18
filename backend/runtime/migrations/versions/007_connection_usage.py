"""Keep bounded chat counters and the latest HTTP limit report per connection."""

import sqlalchemy as sa
from alembic import op

revision = "007"
down_revision = "006"


def upgrade():
    op.create_table(
        "connectionusage",
        sa.Column(
            "owner",
            sa.String(64),
            sa.ForeignKey("workspace.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("name", sa.String(48), primary_key=True),
        sa.Column("activity", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("connectionusage")
