"""Release capacity locks at statement completion for unbudgeted admissions."""

from alembic import op

revision = "048"
down_revision = "047"


def upgrade():
    op.execute("""
        CREATE FUNCTION atomic_register_request(
            p jsonb, p_policy jsonb, p_summary json, p_monitor jsonb, p_bill jsonb
        ) RETURNS TABLE (
            error text, oldest double precision, controlled boolean, started double precision
        ) LANGUAGE plpgsql VOLATILE AS $$
        BEGIN
            SELECT r.* INTO STRICT error, oldest, controlled, started
            FROM shared_register_request(
                p, p_policy, NULL, p_summary, p_monitor, p_bill, NULL
            ) r;
            IF controlled THEN
                -- A budget may have appeared since discovery. Roll back all
                -- registration writes before asking for a staged admission.
                RAISE SQLSTATE 'GW001';
            END IF;
            RETURN NEXT;
        EXCEPTION WHEN SQLSTATE 'GW001' THEN
            RETURN QUERY SELECT 'recheck'::text, NULL::double precision,
                                NULL::boolean, NULL::double precision;
        END;
        $$
    """)


def downgrade():
    op.execute(
        "DROP FUNCTION atomic_register_request(jsonb, jsonb, json, jsonb, jsonb)"
    )
