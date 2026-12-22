"""Use separate index ranges for live capacity and project rate limits."""

from alembic import op

revision = "041"
down_revision = "040"


def upgrade():
    # ix_admission_owner already covers (owner, expires). Released leases
    # still count toward project RPM, even when their connection is cleared.
    op.create_index(
        "ix_admission_project_created",
        "admissionlease",
        ["owner", "project", "created"],
    )
    _install("""
            SELECT active.busy_count, recent.requests, active.project_count, recent.first_request
            INTO busy, rpm, used, oldest
            FROM (
                SELECT count(*) FILTER (WHERE l.connection = provider) AS busy_count,
                       count(*) FILTER (WHERE l.project = project_name) AS project_count
                FROM admissionlease l
                WHERE l.owner = workspace_id AND l.expires > started
            ) active
            CROSS JOIN (
                SELECT count(*) AS requests, min(l.created) AS first_request
                FROM admissionlease l
                WHERE l.owner = workspace_id AND l.project = project_name
                    AND l.created > started - 60
            ) recent
    """)


def downgrade():
    _install("""
            SELECT count(*) FILTER (WHERE l.expires > started AND l.connection = provider),
                   count(*) FILTER (WHERE l.project = project_name AND l.created > started - 60),
                   count(*) FILTER (WHERE l.project = project_name AND l.expires > started),
                   min(l.created) FILTER (WHERE l.project = project_name AND l.created > started - 60)
            INTO busy, rpm, used, oldest FROM admissionlease l
            WHERE l.owner = workspace_id AND (l.expires > started OR l.created > started - 60)
    """)
    op.drop_index("ix_admission_project_created", table_name="admissionlease")


def _install(capacity_query):
    op.execute(f"""
        CREATE OR REPLACE FUNCTION register_request(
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
            provider text := p->>'provider';
            trace text := p->>'trace';
            rev integer;
            busy bigint;
            rpm bigint;
            used bigint;
            activity_ json := p_activity;
        BEGIN
            started := p_started;
            IF started IS NULL THEN
                SELECT w.revision INTO rev FROM workspace w
                WHERE w.id = workspace_id AND w.identity = who
                    AND w.registered_at IS NOT NULL FOR UPDATE;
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
                started := extract(epoch FROM clock_timestamp());
                IF NOT FOUND OR (p_bill->'details'->>'day')::date <>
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

            -- A separate statement after the locks sees leases committed while
            -- waiting. Callers supplying a start time already hold both locks.
{capacity_query};

            error := CASE
                WHEN EXISTS (
                    SELECT 1 FROM providercircuit c WHERE c.owner = workspace_id
                    AND c.connection = provider AND c.model = p->>'circuit_model'
                    AND c.revision = (p->>'revision')::integer AND c.retry_at > 0
                ) THEN 'check_circuit'
                WHEN busy >= (p->>'provider_limit')::integer THEN 'provider_busy'
                WHEN rpm >= (p->>'rpm_limit')::integer THEN 'project_rpm'
                WHEN used >= (p->>'project_limit')::integer THEN 'project_limit'
            END;
            IF error IS NOT NULL THEN
                RETURN NEXT;
                RETURN;
            END IF;

            controlled := EXISTS (
                SELECT 1 FROM costbudget b WHERE b.identity = who
                AND (b.owner IS NULL OR b.owner = workspace_id)
            );
            INSERT INTO admissionlease(trace_id, owner, project, alias_path, created, expires, connection)
            VALUES (trace, workspace_id, project_name, p->'alias_path', started,
                    started + (p->>'lease_seconds')::double precision, provider);
            INSERT INTO requestlog(trace_id, owner, token_id, scope, requested, created, dedupe, data, monitor)
            VALUES (trace, workspace_id, token_id_, p->>'scope', p->>'target',
                    started, p->>'dedupe', p_summary, p_monitor);
            UPDATE apitoken SET activity = activity_
            WHERE owner = workspace_id AND id = token_id_ AND issued_to = who;
            IF NOT controlled AND p_bill IS NOT NULL THEN
                INSERT INTO costcall SELECT * FROM jsonb_populate_record(
                    NULL::costcall, p_bill || jsonb_build_object('created', started)
                );
            END IF;
            RETURN NEXT;
        END;
        $$
    """)
