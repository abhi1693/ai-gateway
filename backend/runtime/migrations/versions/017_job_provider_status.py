"""Preserve the HTTP status returned by the provider on rejected jobs."""

import sqlalchemy as sa
from alembic import op

revision = "017"
down_revision = "016"


def upgrade():
    # Existing router errors cannot tell us what the provider actually returned.
    op.add_column(
        "inferencejob",
        sa.Column(
            "provider_status",
            sa.Integer,
            sa.CheckConstraint("provider_status BETWEEN 100 AND 599"),
        ),
    )


def downgrade():
    op.drop_column("inferencejob", "provider_status")
