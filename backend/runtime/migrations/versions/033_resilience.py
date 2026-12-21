"""Share circuit recovery probes and opaque fallback pins between router workers."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "033"
down_revision = "032"


def upgrade():
    op.create_table(
        "providercircuit",
        sa.Column(
            "owner",
            sa.String(),
            sa.ForeignKey("workspace.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("connection", sa.String(), primary_key=True),
        sa.Column("model", sa.String(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("openings", sa.Integer(), nullable=False),
        sa.Column("retry_at", sa.Float(), nullable=False),
        sa.Column("probes", JSONB, nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("updated", sa.Float(), nullable=False),
    )
    op.create_table(
        "sessionpin",
        sa.Column("digest", sa.String(), primary_key=True),
        sa.Column(
            "token_id",
            sa.String(),
            sa.ForeignKey("apitoken.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("target", sa.String(), nullable=False),
        sa.Column("expires", sa.Float(), nullable=False),
    )
    op.create_index("ix_sessionpin_expires", "sessionpin", ["expires"])
    op.create_index("ix_sessionpin_token", "sessionpin", ["token_id"])


def downgrade():
    op.drop_table("sessionpin")
    op.drop_table("providercircuit")
