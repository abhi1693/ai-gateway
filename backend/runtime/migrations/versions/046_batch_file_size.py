"""Allow upload metadata queries without loading encrypted JSONL."""

import sqlalchemy as sa
from alembic import op

revision = "046"
down_revision = "045"


def upgrade():
    op.add_column("batchinput", sa.Column("size_bytes", sa.Integer()))


def downgrade():
    op.drop_column("batchinput", "size_bytes")
