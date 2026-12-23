"""Index explicit video jobs without decrypting prompts for listing."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "045"
down_revision = "044"


def upgrade():
    op.add_column("inferencejob", sa.Column("video_options", JSONB()))
    op.create_index(
        "ix_job_video",
        "inferencejob",
        ["owner", "token_id", "scope", "created", "id"],
        postgresql_where=sa.text("video_options IS NOT NULL"),
    )


def downgrade():
    op.drop_index("ix_job_video", table_name="inferencejob")
    op.drop_column("inferencejob", "video_options")
