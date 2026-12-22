"""Scope direct admissions to the project and provider they consume."""

from alembic import op

revision = "040"
down_revision = "039"


def upgrade():
    # Share the old lock so in-flight 039 admissions still exclude us.
    # The two-key namespaces are disjoint from bigint advisory locks.
    # Always acquire project before provider, then read time and leases.
    _install("""
                PERFORM pg_advisory_xact_lock_shared(hashtextextended(workspace_id, 39001));
                PERFORM pg_advisory_xact_lock(40001, hashtext(workspace_id || '/' || project_name));
                PERFORM pg_advisory_xact_lock(40002, hashtext(workspace_id || '/' || (p->>'provider')));
    """)


def downgrade():
    _install("PERFORM pg_advisory_xact_lock(hashtextextended(workspace_id, 39001));")


def _install(locks):
    op.execute(f"""
        CREATE OR REPLACE FUNCTION shared_register_request(
            p jsonb, p_policy jsonb, p_activity json, p_summary json,
            p_monitor jsonb, p_bill jsonb, p_started double precision
        ) RETURNS TABLE (
            error text, oldest double precision, controlled boolean, started double precision
        ) LANGUAGE plpgsql VOLATILE AS $$
        DECLARE
            who text := p->>'subject';
            workspace_id text := p->>'owner';
            token_id_ text := p->>'token';
            project_name text := p->>'project';
            rev integer;
            activity_ json := p_activity;
        BEGIN
            started := p_started;
            IF started IS NULL THEN
                SELECT w.revision INTO rev FROM workspace w
                WHERE w.id = workspace_id AND w.identity = who
                    AND w.registered_at IS NOT NULL FOR SHARE;
                IF NOT FOUND OR rev <> (p->>'revision')::integer THEN
                    error := 'recheck';
                    RETURN NEXT;
                    RETURN;
                END IF;
                SELECT t.activity INTO activity_ FROM apitoken t
                WHERE t.digest = p->>'digest' AND t.id = token_id_
                    AND t.owner = workspace_id AND t.issued_to = who
                    AND t.project = project_name AND t.policy::jsonb = p_policy
                    AND t.rate_window IS NULL FOR UPDATE;
                IF NOT FOUND THEN
                    error := 'recheck';
                    RETURN NEXT;
                    RETURN;
                END IF;
                {locks}
                started := extract(epoch FROM clock_timestamp());
                IF (p_bill->'details'->>'day')::date <>
                        (to_timestamp(started) AT TIME ZONE 'UTC')::date THEN
                    error := 'recheck';
                    RETURN NEXT;
                    RETURN;
                END IF;
                activity_ := (activity_::jsonb || jsonb_build_object(
                    'requests', coalesce((activity_->>'requests')::bigint, 0) + 1,
                    'last_used', floor(started)::bigint
                ))::json;
            END IF;

            RETURN QUERY SELECT * FROM register_request(
                p, p_policy, activity_, p_summary, p_monitor, p_bill, started
            );
        END;
        $$
    """)
