"""Retain workspace jobs independently of the submitting credential."""

from alembic import op

revision = "016"
down_revision = "015"


def upgrade():
    # Workspace deletion still cascades. The token ID is part of the authenticated
    # payload binding and must not be cleared when its credential is revoked.
    op.drop_constraint("inferencejob_token_id_fkey", "inferencejob", type_="foreignkey")


def downgrade():
    # Keep existing jobs. Wait for jobs with revoked tokens to age out before
    # restoring the older cascade behavior.
    op.create_foreign_key(
        "inferencejob_token_id_fkey",
        "inferencejob",
        "apitoken",
        ["token_id"],
        ["id"],
        ondelete="CASCADE",
    )
