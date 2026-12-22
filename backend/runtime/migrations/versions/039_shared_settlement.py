"""Allow independent token settlements to share a workspace lock."""

from alembic import op

revision = "039"
down_revision = "038"


def upgrade():
    # The rollup worker takes FOR UPDATE before reading calls. Hold a
    # compatible lock with other writers on already dirty buckets, so the
    # worker cannot publish a summary that misses an uncommitted call.
    op.execute("""
        CREATE OR REPLACE FUNCTION invalidate_cost_buckets() RETURNS trigger LANGUAGE plpgsql AS $$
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
        END $$
    """)

    # Keep 038's entry point intact for routers draining during deployment.
    op.execute("""
        CREATE FUNCTION shared_register_request(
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
                -- Serialize capacity checks after locking the token. Settlements
                -- can release leases in parallel but cannot consume new slots.
                PERFORM pg_advisory_xact_lock(hashtextextended(workspace_id, 39001));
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
    op.execute("""
        CREATE FUNCTION shared_settle_request(
            p_owner text, p_token text, p_subject text, p_provider text, p_model text,
            p_revision integer, p_started double precision, p_summary jsonb,
            p_monitor jsonb, p_receipt jsonb
        ) RETURNS integer LANGUAGE plpgsql VOLATILE AS $$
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
        $$
    """)


def downgrade():
    op.execute("""
        DROP FUNCTION shared_register_request(
            jsonb, jsonb, json, json, jsonb, jsonb, double precision
        )
    """)
    op.execute("""
        DROP FUNCTION shared_settle_request(
            text, text, text, text, text, integer, double precision, jsonb, jsonb, jsonb
        )
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION invalidate_cost_buckets() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO costbucket(owner,span,bucket)
                VALUES(NEW.owner,3600,floor(NEW.created/3600)::bigint*3600),
                      (NEW.owner,86400,floor(NEW.created/86400)::bigint*86400)
            ON CONFLICT(owner,span,bucket) DO UPDATE SET data=NULL WHERE costbucket.data IS NOT NULL;
            RETURN NEW;
        END $$;
    """)
