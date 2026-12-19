"""Encrypted, token-scoped background inference jobs."""

import sqlalchemy as sa
from alembic import op

revision = "014"
down_revision = "013"


def upgrade():
    op.create_table(
        "inferencejob",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column(
            "owner",
            sa.String,
            sa.ForeignKey("workspace.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "token_id",
            sa.String,
            sa.ForeignKey("apitoken.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("scope", sa.String, nullable=False),
        sa.Column("dedupe", sa.String, nullable=False, unique=True),
        sa.Column("fingerprint", sa.String, nullable=False),
        sa.Column("status", sa.String, nullable=False),
        sa.Column("created", sa.Float, nullable=False),
        sa.Column("deadline", sa.Float, nullable=False),
        sa.Column("available", sa.Float, nullable=False),
        sa.Column("started", sa.Float),
        sa.Column("finished", sa.Float),
        sa.Column("ticket", sa.String),
        sa.Column("lease_until", sa.Float),
        sa.Column("expires", sa.Float),
        sa.Column("trace_id", sa.String),
        sa.Column("error_code", sa.String),
        sa.Column("http_status", sa.Integer),
        sa.Column("request", sa.LargeBinary),
        sa.Column("response", sa.LargeBinary),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'cancelling', 'cancelled', 'succeeded', 'failed', 'expired', 'interrupted')"
        ),
        sa.CheckConstraint(
            "(status IN ('running','cancelling')) = (ticket IS NOT NULL AND lease_until IS NOT NULL)"
        ),
        sa.CheckConstraint(
            "(status IN ('queued','running','cancelling')) = (finished IS NULL)"
        ),
        sa.CheckConstraint("(status = 'queued') = (request IS NOT NULL)"),
        sa.CheckConstraint("(status = 'succeeded') = (response IS NOT NULL)"),
    )
    op.create_index(
        "ix_job_queue",
        "inferencejob",
        ["available", "created", "id"],
        postgresql_where=sa.text("finished IS NULL"),
    )
    op.create_index(
        "ix_job_owner", "inferencejob", ["owner", "token_id", "scope", "created", "id"]
    )
    op.create_index(
        "ix_job_active",
        "inferencejob",
        ["owner", "lease_until"],
        postgresql_where=sa.text("finished IS NULL"),
    )
    op.create_index("ix_job_cleanup", "inferencejob", ["finished"])
    op.create_index(
        "ix_job_expiry",
        "inferencejob",
        ["expires"],
        postgresql_where=sa.text("response IS NOT NULL"),
    )


def downgrade():
    op.drop_table("inferencejob")
