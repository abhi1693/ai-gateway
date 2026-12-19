"""Workspace job history and the qualified routing target."""

import sqlalchemy as sa
from alembic import op

revision = "015"
down_revision = "014"


def upgrade():
    op.add_column("inferencejob", sa.Column("target", sa.String))
    # The journal already knows the target for admitted jobs. Never open a
    # request or result to populate the workspace index.
    op.execute("""
        UPDATE inferencejob j SET target = r.requested
        FROM requestlog r WHERE r.trace_id = j.trace_id
          AND r.owner = j.owner AND r.token_id = j.token_id
    """)
    op.create_index("ix_job_history", "inferencejob", ["owner", "created", "id"])


def downgrade():
    op.drop_index("ix_job_history", table_name="inferencejob")
    op.drop_column("inferencejob", "target")
