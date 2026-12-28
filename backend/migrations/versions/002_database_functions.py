"""Atomic request operations and database triggers."""

from alembic import op

revision = "runtime"
down_revision = "schema"


def upgrade():
    op.execute("""
CREATE FUNCTION add_request_usage(activity jsonb, started double precision, tokens bigint, connection_usage boolean) RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
        DECLARE
            stamp timestamp := to_timestamp(started) AT TIME ZONE 'UTC';
            period text;
            bucket text;
            previous jsonb;
            counters jsonb;
        BEGIN
            FOREACH period IN ARRAY ARRAY['day', 'month'] LOOP
                bucket := to_char(stamp, CASE period WHEN 'day' THEN 'YYYY-MM-DD' ELSE 'YYYY-MM' END);
                previous := CASE WHEN activity->period->>'window' = bucket THEN activity->period END;
                counters := jsonb_build_object(
                    'window', bucket,
                    'tokens', coalesce((previous->>'tokens')::bigint, 0) + tokens,
                    'unreported', coalesce((previous->>'unreported')::bigint, 0) + (tokens = 0)::integer
                );
                IF connection_usage THEN
                    counters := counters || jsonb_build_object(
                        'requests', coalesce((previous->>'requests')::bigint, 0) + 1
                    );
                END IF;
                activity := jsonb_set(activity, ARRAY[period], counters);
            END LOOP;
            IF connection_usage THEN
                activity := activity || jsonb_build_object(
                    'last_used', greatest(floor(started)::bigint, (activity->>'last_used')::bigint)
                );
            END IF;
            RETURN activity;
        END;
        $$;
    """)
    op.execute("""
CREATE FUNCTION atomic_register_request(p jsonb, p_policy jsonb, p_summary json, p_monitor jsonb, p_bill jsonb) RETURNS TABLE(error text, oldest double precision, controlled boolean, started double precision)
    LANGUAGE plpgsql
    AS $$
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
        $$;
    """)
    op.execute("""
CREATE FUNCTION atomic_settle_request(p_owner text, p_token text, p_subject text, p_provider text, p_model text, p_revision integer, p_started double precision, p_summary jsonb, p_monitor jsonb, p_receipt jsonb) RETURNS integer
    LANGUAGE plpgsql
    AS $$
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
        $$;
    """)
    op.execute("""
CREATE FUNCTION flag_catalog_hour() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF (TG_OP <> 'INSERT' AND OLD.data->'live'->'offerings' <> '[]'::jsonb)
                OR (TG_OP <> 'DELETE' AND NEW.data->'live'->'offerings' <> '[]'::jsonb) THEN
                INSERT INTO catalogpending VALUES (coalesce(NEW.bucket,OLD.bucket))
                    ON CONFLICT(bucket) DO UPDATE SET bucket=excluded.bucket;
            END IF;
            RETURN NULL;
        END $$;
    """)
    op.execute("""
CREATE FUNCTION invalidate_cost_buckets() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        DECLARE
            period integer;
            stamp bigint;
        BEGIN
            FOREACH period IN ARRAY ARRAY[3600, 86400] LOOP
                stamp := floor(NEW.created / period)::bigint * period;
                PERFORM 1 FROM costbucket
                WHERE owner = NEW.owner AND span = period AND bucket = stamp
                    AND data IS NULL FOR SHARE;
                IF NOT FOUND THEN
                    INSERT INTO costbucket(owner, span, bucket)
                    VALUES (NEW.owner, period, stamp)
                    ON CONFLICT(owner, span, bucket) DO UPDATE SET data = NULL
                        WHERE costbucket.data IS NOT NULL;
                END IF;
            END LOOP;
            RETURN NEW;
        END $$;
    """)
    op.execute("""
CREATE FUNCTION invalidate_monitor_hour() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        DECLARE
            hour_start bigint;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                hour_start := floor(NEW.created/3600)::bigint * 3600;
                IF hour_start + 3600 > extract(epoch FROM clock_timestamp()) THEN
                    INSERT INTO monitorhour(owner, bucket) VALUES (NEW.owner, hour_start)
                        ON CONFLICT DO NOTHING;
                ELSE
                    INSERT INTO monitorhour(owner, bucket) VALUES (NEW.owner, hour_start)
                        ON CONFLICT (owner, bucket) DO UPDATE SET data = NULL, refreshed = NULL;
                END IF;
            ELSE
                hour_start := floor(OLD.created/3600)::bigint * 3600;
                IF hour_start + 3600 <= extract(epoch FROM clock_timestamp()) THEN
                    UPDATE monitorhour SET data = NULL, refreshed = NULL
                        WHERE owner = OLD.owner AND bucket = hour_start;
                END IF;
            END IF;
            RETURN NULL;
        END $$;
    """)
    op.execute("""
CREATE FUNCTION keep_connection_ids() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            SELECT coalesce(jsonb_object_agg(k, coalesce(NEW.connection_ids->>k,
                replace(gen_random_uuid()::text,'-',''))),'{}'::jsonb)
            INTO NEW.connection_ids
            FROM jsonb_object_keys(coalesce(NEW.config::jsonb->'accounts','{}'::jsonb)
                                 || coalesce(NEW.config::jsonb->'providers','{}'::jsonb)) AS n(k);
            RETURN NEW;
        END $$;


SET default_tablespace = '';

SET default_table_access_method = heap;
    """)
    op.execute("""
CREATE FUNCTION lock_settlement(p_owner text, p_token text, p_subject text, p_provider text, p_model text) RETURNS TABLE(workspace_revision integer, token_activity json, connection_activity json, controlled boolean, circuit providercircuit)
    LANGUAGE plpgsql
    AS $$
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
        $$;
    """)
    op.execute("""
CREATE FUNCTION register_request(p jsonb, p_policy jsonb, p_activity json, p_summary json, p_monitor jsonb, p_bill jsonb, p_started double precision) RETURNS TABLE(error text, oldest double precision, controlled boolean, started double precision)
    LANGUAGE plpgsql
    AS $$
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
    ;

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
        $$;
    """)
    op.execute("""
CREATE FUNCTION settle_request(p_owner text, p_token text, p_subject text, p_provider text, p_model text, p_revision integer, p_started double precision, p_summary jsonb, p_monitor jsonb, p_receipt jsonb) RETURNS integer
    LANGUAGE plpgsql
    AS $$
        DECLARE
            locked record;
            bill costcall;
            elapsed integer;
            finished timestamptz;
        BEGIN
            SELECT * INTO STRICT locked FROM lock_settlement(
                p_owner, p_token, p_subject, p_provider, p_model
            );
            finished := clock_timestamp();
            -- NULL is a handoff to staged settlement before any writes.
            IF locked.token_activity IS NULL OR locked.controlled
                OR locked.workspace_revision IS DISTINCT FROM p_revision
                OR (locked.circuit).owner IS NOT NULL
                OR locked.token_activity->'pending' IS NOT NULL
                OR (to_timestamp(p_started) AT TIME ZONE 'UTC')::date <>
                   (finished AT TIME ZONE 'UTC')::date THEN
                RETURN NULL;
            END IF;
            bill := jsonb_populate_record(NULL::costcall, p_receipt);
            elapsed := bill.elapsed_ms + round(
                extract(epoch FROM finished - statement_timestamp()) * 1000
            )::integer;

            UPDATE apitoken SET activity = add_request_usage(
                locked.token_activity::jsonb, p_started, coalesce(bill.tokens, 0), false
            )::json WHERE owner = p_owner AND id = p_token AND issued_to = p_subject;

            INSERT INTO connectionusage(owner, name, activity)
            VALUES (p_owner, p_provider, add_request_usage(
                coalesce(locked.connection_activity::jsonb, '{}'::jsonb),
                p_started, coalesce(bill.tokens, 0), true
            )::json)
            ON CONFLICT (owner, name) DO UPDATE SET activity = excluded.activity;

            UPDATE costcall SET
                usd = bill.usd, reserved = bill.reserved, savings = bill.savings,
                tokens = bill.tokens, state = bill.state, success = bill.success,
                details = bill.details, outcome = bill.outcome,
                operation = bill.operation, elapsed_ms = elapsed
            WHERE id = bill.id AND state = 'pending';

            UPDATE requestlog SET
                data = jsonb_set(p_summary, '{elapsed_ms}', to_jsonb(elapsed))::json,
                monitor = p_monitor
            WHERE trace_id = bill.trace_id;
            UPDATE admissionlease SET connection = NULL, expires = 0
            WHERE trace_id = bill.trace_id;
            RETURN elapsed;
        END;
        $$;
    """)
    op.execute("""
CREATE FUNCTION shared_register_request(p jsonb, p_policy jsonb, p_activity json, p_summary json, p_monitor jsonb, p_bill jsonb, p_started double precision) RETURNS TABLE(error text, oldest double precision, controlled boolean, started double precision)
    LANGUAGE plpgsql
    AS $$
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

                PERFORM pg_advisory_xact_lock_shared(hashtextextended(workspace_id, 39001));
                PERFORM pg_advisory_xact_lock(40001, hashtext(workspace_id || '/' || project_name));
                PERFORM pg_advisory_xact_lock(40002, hashtext(workspace_id || '/' || (p->>'provider')));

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
        $$;
    """)
    op.execute("""
CREATE FUNCTION shared_settle_request(p_owner text, p_token text, p_subject text, p_provider text, p_model text, p_revision integer, p_started double precision, p_summary jsonb, p_monitor jsonb, p_receipt jsonb) RETURNS integer
    LANGUAGE plpgsql
    AS $$
        DECLARE
            activity_ json;
            bill costcall;
            elapsed integer;
            finished timestamptz;
        BEGIN
            -- Configuration edits and staged settlement
            -- still take FOR UPDATE. Other successful requests can overlap.
            PERFORM 1 FROM workspace w
            WHERE w.id = p_owner AND w.revision = p_revision FOR SHARE;
            IF NOT FOUND THEN
                RETURN NULL;
            END IF;

            SELECT t.activity INTO activity_ FROM apitoken t
            WHERE t.id = p_token AND t.owner = p_owner AND t.issued_to = p_subject
            FOR UPDATE;
            IF NOT FOUND OR activity_->'pending' IS NOT NULL THEN
                RETURN NULL;
            END IF;

            -- A concurrent first use can create this row. Take its lock
            -- before checking UTC rollover and computing elapsed time.
            PERFORM 1 FROM connectionusage
            WHERE owner = p_owner AND name = p_provider FOR UPDATE;
            IF NOT FOUND THEN
                INSERT INTO connectionusage(owner, name, activity)
                VALUES (p_owner, p_provider, '{}'::json)
                ON CONFLICT (owner, name) DO NOTHING;
                PERFORM 1 FROM connectionusage
                WHERE owner = p_owner AND name = p_provider FOR UPDATE;
            END IF;
            finished := clock_timestamp();
            IF EXISTS (
                SELECT 1 FROM costbudget b WHERE b.identity = p_subject
                AND (b.owner IS NULL OR b.owner = p_owner)
            ) OR EXISTS (
                SELECT 1 FROM providercircuit c WHERE c.owner = p_owner
                AND c.connection = p_provider AND c.model = p_model
            )
                OR (to_timestamp(p_started) AT TIME ZONE 'UTC')::date <>
                   (finished AT TIME ZONE 'UTC')::date THEN
                RETURN NULL;
            END IF;
            bill := jsonb_populate_record(NULL::costcall, p_receipt);
            elapsed := bill.elapsed_ms + round(
                extract(epoch FROM finished - statement_timestamp()) * 1000
            )::integer;

            UPDATE apitoken SET activity = add_request_usage(
                activity_::jsonb, p_started, coalesce(bill.tokens, 0), false
            )::json WHERE owner = p_owner AND id = p_token AND issued_to = p_subject;

            UPDATE connectionusage SET activity = add_request_usage(
                activity::jsonb, p_started, coalesce(bill.tokens, 0), true
            )::json WHERE owner = p_owner AND name = p_provider;

            UPDATE costcall SET
                usd = bill.usd, reserved = bill.reserved, savings = bill.savings,
                tokens = bill.tokens, state = bill.state, success = bill.success,
                details = bill.details, outcome = bill.outcome,
                operation = bill.operation, elapsed_ms = elapsed
            WHERE id = bill.id AND state = 'pending';

            UPDATE requestlog SET
                data = jsonb_set(p_summary, '{elapsed_ms}', to_jsonb(elapsed))::json,
                monitor = p_monitor
            WHERE trace_id = bill.trace_id;
            UPDATE admissionlease SET connection = NULL, expires = 0
            WHERE trace_id = bill.trace_id;
            RETURN elapsed;
        END;
        $$;
    """)
    op.execute("""
CREATE TRIGGER catalog_hour_changed AFTER INSERT OR DELETE OR UPDATE OF data ON monitorhour FOR EACH ROW EXECUTE FUNCTION flag_catalog_hour();
    """)
    op.execute("""
CREATE TRIGGER invalidate_cost AFTER INSERT OR UPDATE ON costcall FOR EACH ROW EXECUTE FUNCTION invalidate_cost_buckets();
    """)
    op.execute("""
CREATE TRIGGER requests_hour AFTER INSERT OR DELETE OR UPDATE OF data, delivery ON requestlog FOR EACH ROW EXECUTE FUNCTION invalidate_monitor_hour();
    """)
    op.execute("""
CREATE TRIGGER workspace_connection_ids BEFORE INSERT OR UPDATE OF config ON workspace FOR EACH ROW EXECUTE FUNCTION keep_connection_ids();
    """)
    op.execute("""
CREATE FUNCTION record_workspace_answer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO workspaceanswer(owner) VALUES (NEW.owner) ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$
    """)
    op.execute("""
CREATE TRIGGER workspace_answer AFTER INSERT OR UPDATE OF success ON costcall
FOR EACH ROW WHEN (NEW.success IS TRUE) EXECUTE FUNCTION record_workspace_answer()
    """)


def downgrade():
    raise RuntimeError("Cannot downgrade the schema baseline")
