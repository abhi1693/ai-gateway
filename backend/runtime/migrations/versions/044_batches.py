"""Encrypted batch input files and durable grouping of existing jobs."""

import sqlalchemy as sa
from alembic import op

revision = "044"
down_revision = "043"


def upgrade():
    op.create_table(
        "batchinput",
        sa.Column("id", sa.String, primary_key=True),
        sa.Column(
            "owner",
            sa.String,
            sa.ForeignKey("workspace.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_id", sa.String, nullable=False),
        sa.Column("scope", sa.String, nullable=False),
        sa.Column("created", sa.Float, nullable=False),
        sa.Column("payload", sa.LargeBinary, nullable=False),
    )
    op.create_index("ix_batchinput_owner", "batchinput", ["owner", "created"])
    op.add_column("inferencejob", sa.Column("group_id", sa.String))
    op.add_column("inferencejob", sa.Column("group_item", sa.LargeBinary))
    op.create_index(
        "ix_job_group",
        "inferencejob",
        ["group_id"],
        postgresql_where=sa.text("group_id IS NOT NULL"),
    )


def downgrade():
    op.drop_index("ix_job_group", table_name="inferencejob")
    op.drop_column("inferencejob", "group_item")
    op.drop_column("inferencejob", "group_id")
    op.drop_table("batchinput")
