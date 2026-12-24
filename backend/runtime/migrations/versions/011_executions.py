"""Payload-free execution journals, shared capacity and route revisions."""

import sqlalchemy as sa
from alembic import op

revision = "011"
down_revision = "010"


def owner() -> sa.Column[str]:
    return sa.Column(
        "owner",
        sa.String,
        sa.ForeignKey("workspace.id", ondelete="CASCADE"),
        nullable=False,
    )


def upgrade() -> None:
    op.create_table(
        "routeversion",
        owner(),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("created", sa.BigInteger, nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
        sa.PrimaryKeyConstraint("owner", "name", "revision"),
    )
    op.create_table(
        "requestlog",
        sa.Column("trace_id", sa.String(32), primary_key=True),
        owner(),
        sa.Column(
            "token_id",
            sa.String,
            sa.ForeignKey("apitoken.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("requested", sa.String, nullable=False),
        sa.Column("created", sa.Float, nullable=False),
        sa.Column("dedupe", sa.String(64), unique=True),
        sa.Column("data", sa.JSON, nullable=False),
    )
    op.create_index("ix_requests_token", "requestlog", ["token_id", "scope", "created"])
    op.create_index(
        "ix_requests_owner", "requestlog", ["owner", "requested", "created"]
    )
    op.create_index("ix_requests_created", "requestlog", ["created"])
    # Independent leases keep a revoked token's in-flight streams counted.
    op.create_table(
        "admissionlease",
        sa.Column("trace_id", sa.String(32), primary_key=True),
        owner(),
        sa.Column("project", sa.String, nullable=False),
        sa.Column("route", sa.String, nullable=False),
        sa.Column("connection", sa.String),
        sa.Column("created", sa.Float, nullable=False),
        sa.Column("expires", sa.Float, nullable=False),
    )
    op.create_index("ix_admission_owner", "admissionlease", ["owner", "expires"])


def downgrade() -> None:
    for table in ("admissionlease", "requestlog", "routeversion"):
        op.drop_table(table)
