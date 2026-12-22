"""Keep token rate windows separate from usage and settlement JSON."""

from alembic import op

revision = "036"
down_revision = "035"


def upgrade():
    op.execute("ALTER TABLE apitoken ADD COLUMN rate_window double precision[]")
    op.execute("""
        UPDATE apitoken SET
            rate_window = NULLIF(ARRAY(
                SELECT value::double precision
                FROM json_array_elements_text(activity->'recent') WITH ORDINALITY
                ORDER BY ordinality
            ), '{}'),
            activity = (activity::jsonb - 'recent')::json
        WHERE activity->'recent' IS NOT NULL
    """)
    # Prevent a stale router from admitting against a second, empty JSON window.
    op.execute("""
        ALTER TABLE apitoken ADD CONSTRAINT token_window_outside_activity
        CHECK (activity->'recent' IS NULL)
    """)


def downgrade():
    op.execute("ALTER TABLE apitoken DROP CONSTRAINT token_window_outside_activity")
    op.execute("""
        UPDATE apitoken SET activity =
            (activity::jsonb || jsonb_build_object('recent', rate_window))::json
        WHERE rate_window IS NOT NULL
    """)
    op.execute("ALTER TABLE apitoken DROP COLUMN rate_window")
