"""Keep sanitized provider diagnostics for failed inference jobs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "019"
down_revision = "018"


def upgrade():
    # Older jobs kept only an HTTP status. Do not infer a reason for them.
    op.add_column("inferencejob", sa.Column("provider_error", JSONB, nullable=True))


def downgrade():
    op.drop_column("inferencejob", "provider_error")
