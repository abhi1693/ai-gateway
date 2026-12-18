"""PostgreSQL baseline matching existing installations at revision 008."""

import sqlalchemy as sa
from alembic import op

revision = "008"
down_revision = None


def upgrade():
    op.create_table(
        "workspace",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("identity", sa.String(64), unique=True),
        sa.Column("registered_at", sa.BigInteger(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("rules", sa.JSON(), nullable=False),
        sa.Column("credentials", sa.JSON(), nullable=False),
    )
    op.create_table(
        "apitoken",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("id", sa.String(64), nullable=False, unique=True),
        sa.Column(
            "owner",
            sa.String(64),
            sa.ForeignKey("workspace.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("issued_to", sa.String(64), nullable=True),
        sa.Column("policy", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "activity", sa.JSON(), nullable=False, server_default=sa.text("'{}'")
        ),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("project", sa.String(48), nullable=False),
        sa.Column("created", sa.BigInteger(), nullable=False),
    )
    op.create_table(
        "browser",
        sa.Column("digest", sa.String(64), primary_key=True),
        sa.Column("expires", sa.BigInteger(), nullable=False, index=True),
        sa.Column("data", sa.JSON(), nullable=False),
    )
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
    op.create_table(
        "resetattempt",
        sa.Column(
            "owner",
            sa.String(64),
            sa.ForeignKey("workspace.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("key", sa.String(36), primary_key=True),
        sa.Column("account", sa.String(64), nullable=False),
        sa.Column("at", sa.BigInteger(), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
    )
    op.create_index("ix_resetattempt_owner_at", "resetattempt", ["owner", "at"])


def downgrade():
    raise RuntimeError("Cannot downgrade below the PostgreSQL baseline")
