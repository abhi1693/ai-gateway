"""Roll back first-use writes when statement-level settlement needs staged checks."""

from alembic import op

revision = "049"
down_revision = "048"


def upgrade():
    op.execute("""
        CREATE FUNCTION atomic_settle_request(
            p_owner text, p_token text, p_subject text, p_provider text, p_model text,
            p_revision integer, p_started double precision, p_summary jsonb,
            p_monitor jsonb, p_receipt jsonb
        ) RETURNS integer LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            elapsed integer;
        BEGIN
            elapsed := shared_settle_request(
                p_owner, p_token, p_subject, p_provider, p_model, p_revision,
                p_started, p_summary, p_monitor, p_receipt
            );
            IF elapsed IS NULL THEN
                -- A late budget, circuit or day change can follow insertion
                -- of the first connectionusage row. Undo that insert too.
                RAISE SQLSTATE 'GW002';
            END IF;
            RETURN elapsed;
        EXCEPTION WHEN SQLSTATE 'GW002' THEN
            RETURN NULL;
        END;
        $$
    """)


def downgrade():
    op.execute("""
        DROP FUNCTION atomic_settle_request(
            text, text, text, text, text, integer, double precision, jsonb, jsonb, jsonb
        )
    """)
