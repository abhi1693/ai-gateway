"""Atomically settle ordinary successful requests after the workspace lock."""

from alembic import op

revision = "038"
down_revision = "037"


def upgrade():
    op.execute("""
        CREATE FUNCTION add_request_usage(
            activity jsonb, started double precision, tokens bigint, connection_usage boolean
        ) RETURNS jsonb LANGUAGE plpgsql AS $$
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
        $$
    """)
    op.execute("""
        CREATE FUNCTION settle_request(
            p_owner text, p_token text, p_subject text, p_provider text, p_model text,
            p_revision integer, p_started double precision, p_summary jsonb,
            p_monitor jsonb, p_receipt jsonb
        ) RETURNS integer LANGUAGE plpgsql VOLATILE AS $$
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
        $$
    """)


def downgrade():
    op.execute("""
        DROP FUNCTION settle_request(
            text, text, text, text, text, integer, double precision, jsonb, jsonb, jsonb
        )
    """)
    op.execute(
        "DROP FUNCTION add_request_usage(jsonb, double precision, bigint, boolean)"
    )
