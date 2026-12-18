"""Preserve existing grants and token digests while adding optional restrictions."""

import sqlalchemy as sa
from alembic import op

revision = "005"
down_revision = "004"


def upgrade():
    for name in ("policy", "activity"):
        op.add_column(
            "apitoken",
            sa.Column(name, sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        )


def downgrade():
    # Older routers cannot enforce these restrictions.
    if op.get_bind().scalar(
        sa.text("SELECT count(*) FROM apitoken WHERE CAST(policy AS TEXT) <> '{}'")
    ):
        raise RuntimeError("Cannot downgrade while token policies exist")
    op.drop_column("apitoken", "activity")
    op.drop_column("apitoken", "policy")
