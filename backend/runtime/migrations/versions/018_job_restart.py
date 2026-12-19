"""Retain one encrypted input for manual restarts during job history."""

import sqlalchemy as sa
from alembic import op

revision = "018"
down_revision = "017"


def upgrade():
    # Migration 014 required the input to disappear on claim. Existing
    # terminal jobs have no recoverable input and keep their NULL value.
    op.drop_constraint("inferencejob_check2", "inferencejob", type_="check")
    op.create_check_constraint(
        "ck_job_queued_input",
        "inferencejob",
        "status <> 'queued' OR request IS NOT NULL",
    )
    op.add_column("inferencejob", sa.Column("restart_of", sa.String))


def downgrade():
    op.drop_column("inferencejob", "restart_of")
    op.drop_constraint("ck_job_queued_input", "inferencejob", type_="check")
    op.execute("UPDATE inferencejob SET request = NULL WHERE status <> 'queued'")
    op.create_check_constraint(
        "inferencejob_check2",
        "inferencejob",
        "(status = 'queued') = (request IS NOT NULL)",
    )
