"""Reconcile behavior-critical objects from databases predating the baseline.

The table shape is already current; this revision restores the token rate-window
invariant and installs the current cost invalidation and settlement behavior.
"""

from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'apitoken'::regclass
                  AND conname = 'token_window_outside_activity'
            ) THEN
                ALTER TABLE apitoken ADD CONSTRAINT token_window_outside_activity
                    CHECK (activity->'recent' IS NULL);
            END IF;
        END $$;
    """)
    op.execute("""
CREATE OR REPLACE FUNCTION invalidate_cost_buckets() RETURNS trigger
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
CREATE OR REPLACE FUNCTION shared_settle_request(p_owner text, p_token text, p_subject text, p_provider text, p_model text, p_revision integer, p_started double precision, p_summary jsonb, p_monitor jsonb, p_receipt jsonb) RETURNS integer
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


def downgrade():
    raise RuntimeError("This revision restores current database invariants")
