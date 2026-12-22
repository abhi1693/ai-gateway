"""Lock the workspace and read fresh settlement state in one round trip."""

from alembic import op

revision = "035"
down_revision = "034"


def upgrade():
    op.execute("""
        CREATE FUNCTION lock_settlement(
            p_owner text, p_token text, p_subject text, p_provider text, p_model text
        ) RETURNS TABLE (
            workspace_revision integer, token_activity json, connection_activity json,
            controlled boolean, circuit providercircuit
        ) LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            SELECT w.revision INTO workspace_revision
            FROM workspace w WHERE w.id = p_owner FOR UPDATE;

            -- READ COMMITTED gives this separate statement a fresh snapshot after
            -- any wait above. A single joined SELECT could see stale counters.
            RETURN QUERY
            SELECT workspace_revision, t.activity, u.activity, EXISTS (
                SELECT 1 FROM costbudget b WHERE b.identity = p_subject
                    AND (b.owner IS NULL OR b.owner = p_owner)
            ), c
            FROM apitoken t
            LEFT JOIN connectionusage u ON u.owner = t.owner AND u.name = p_provider
            LEFT JOIN providercircuit c ON c.owner = t.owner
                AND c.connection = p_provider AND c.model = p_model
            WHERE t.id = p_token AND t.owner = p_owner AND t.issued_to = p_subject
            FOR UPDATE OF t;

            -- A revoked token still needs the workspace revision for cleanup.
            IF NOT FOUND THEN
                RETURN NEXT;
            END IF;
        END;
        $$
    """)


def downgrade():
    op.execute("DROP FUNCTION lock_settlement(text, text, text, text, text)")
