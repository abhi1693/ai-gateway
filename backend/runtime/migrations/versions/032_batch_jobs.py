"""Separate opt-in Batch jobs from the interactive job queue."""

from alembic import op

revision = "032"
down_revision = "031"


def upgrade():
    op.execute(
        "ALTER TABLE inferencejob ADD COLUMN batch boolean NOT NULL DEFAULT false"
    )


def downgrade():
    # Older workers must never dispatch a pending Batch job as standard chat.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM inferencejob WHERE batch AND finished IS NULL) THEN
                RAISE EXCEPTION 'Pending Batch jobs';
            END IF;
        END $$
    """)
    op.execute("ALTER TABLE inferencejob DROP COLUMN batch")
