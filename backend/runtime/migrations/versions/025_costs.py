"""Private provider call ledger, budget windows, and reporting history."""

from alembic import op

revision = "025"
down_revision = "024"


def upgrade():
    op.execute("""
        CREATE TABLE costcall (
            id varchar PRIMARY KEY,
            owner varchar NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            trace_id varchar NOT NULL, ordinal int NOT NULL, role varchar NOT NULL,
            created double precision NOT NULL, token_id varchar NOT NULL,
            provider varchar, connection_id varchar, connection varchar,
            channel varchar NOT NULL, model varchar NOT NULL, canonical varchar, offering varchar,
            operation varchar NOT NULL, route varchar, pool varchar, version varchar,
            source varchar NOT NULL, benchmark boolean NOT NULL DEFAULT false,
            chat_id varchar, turn_id varchar, job_id varchar,
            payer varchar NOT NULL DEFAULT 'workspace', state varchar NOT NULL,
            usd numeric(34,12) CHECK (usd >= 0),
            reserved numeric(34,12) NOT NULL DEFAULT 0 CHECK (reserved >= 0),
            savings numeric(34,12), tokens bigint, success boolean,
            outcome varchar, accepted boolean, elapsed_ms bigint,
            details jsonb NOT NULL, revision int NOT NULL DEFAULT 1,
            UNIQUE(trace_id,role,ordinal)
        );
        CREATE INDEX cost_owner_time ON costcall(owner,created DESC,id);
        CREATE INDEX cost_pending ON costcall(created) WHERE state='pending';
        CREATE INDEX cost_chat ON costcall(owner,chat_id) WHERE chat_id IS NOT NULL;
        CREATE INDEX cost_connection ON costcall(owner,connection_id,model,created);
        CREATE TABLE costbudget (
            id varchar PRIMARY KEY, identity varchar NOT NULL,
            owner varchar REFERENCES workspace(id) ON DELETE CASCADE,
            scope varchar NOT NULL, subject varchar NOT NULL,
            period varchar NOT NULL CHECK (period IN ('day','month')),
            mode varchar NOT NULL CHECK (mode IN ('track','alert','enforce')),
            limit_usd numeric(34,12) NOT NULL CHECK (limit_usd>0),
            thresholds jsonb NOT NULL, revision int NOT NULL DEFAULT 1,
            UNIQUE NULLS NOT DISTINCT (identity,owner,scope,subject,period)
        );
        CREATE TABLE costperiod (
            budget_id varchar NOT NULL REFERENCES costbudget(id) ON DELETE CASCADE,
            start bigint NOT NULL, spent numeric(34,12) NOT NULL,
            reserved numeric(34,12) NOT NULL, unresolved bigint NOT NULL,
            alerts jsonb NOT NULL,
            PRIMARY KEY (budget_id,start),
            CHECK (spent>=0 AND reserved>=0 AND unresolved>=0)
        );
        CREATE TABLE costadjustment (
            call_id varchar NOT NULL REFERENCES costcall(id) ON DELETE CASCADE,
            revision int NOT NULL, created bigint NOT NULL, actor varchar NOT NULL,
            reason varchar NOT NULL, previous jsonb NOT NULL, updated jsonb NOT NULL,
            PRIMARY KEY (call_id,revision)
        );
        CREATE TABLE coststatement (
            id varchar PRIMARY KEY, owner varchar NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            provider varchar NOT NULL, connection_id varchar,
            start bigint NOT NULL, "end" bigint NOT NULL,
            usd numeric(34,12) NOT NULL CHECK (usd>=0), created bigint NOT NULL
        );
        CREATE INDEX cost_statement_owner ON coststatement(owner,created);
        CREATE TABLE costbucket (
            owner varchar NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            span int NOT NULL, bucket bigint NOT NULL, data jsonb,
            PRIMARY KEY (owner,span,bucket)
        );
        CREATE INDEX cost_dirty ON costbucket(bucket) WHERE data IS NULL;

        -- One-time evidence-only import. Do not resolve old labels against
        -- today's connections, channels, or catalog. Preserve recorded zeros.
        WITH calls AS (
            SELECT r.owner,r.trace_id,r.token_id,r.created,r.requested,r.data::jsonb AS data,
                a.x, a.i-1 AS ordinal,coalesce(a.x->>'role','answer') AS role, l.link,
                CASE WHEN jsonb_typeof(a.x->'usage_estimate_usd')='number'
                  THEN (a.x->>'usage_estimate_usd')::numeric END AS usd
            FROM requestlog r CROSS JOIN LATERAL (
                SELECT * FROM jsonb_array_elements(r.data::jsonb->'attempts') WITH ORDINALITY
                UNION ALL
                SELECT * FROM jsonb_array_elements(r.data::jsonb->'auxiliary') WITH ORDINALITY
            ) AS a(x,i)
            LEFT JOIN LATERAL (
                SELECT link FROM jsonb_array_elements(r.monitor->'calls') AS t(link)
                WHERE link->>'role'=coalesce(a.x->>'role','answer')
                AND link->>'index'=(a.i-1)::text LIMIT 1
            ) AS l ON true
            WHERE a.x->>'dispatched'='true'
        ), numbered AS (
            SELECT *,row_number() OVER (PARTITION BY trace_id ORDER BY
                (role='answer') DESC,ordinal DESC) AS rn FROM calls
        )
        INSERT INTO costcall(id,owner,trace_id,ordinal,role,created,token_id,provider,
             connection_id,connection,channel,model,canonical,offering,operation,route,pool,
             version,source,benchmark,state,usd,tokens,success,outcome,accepted,elapsed_ms,details)
        SELECT replace(gen_random_uuid()::text,'-',''),owner,trace_id,ordinal,role,
            created,token_id,link->>'provider_id',link->>'connection_id',link->>'connection',
            CASE WHEN x->>'subscription'='true' THEN 'subscription' ELSE 'api' END,
            coalesce(x->>'model','Unknown'),link->>'model_id',link->>'offering_id',
            coalesce(link->>'operation',CASE WHEN x ? 'generated_images' THEN 'image' ELSE 'unknown' END),
            CASE WHEN requested LIKE 'route/%' THEN split_part(requested,'/',2) END,
            CASE WHEN link->>'target' LIKE 'pool/%' THEN split_part(link->>'target','/',2) END,
            data->>'policy_id','history',coalesce((data->>'benchmark')::boolean,false),
            CASE WHEN x->>'subscription'='true' THEN 'subscription'
              WHEN usd IS NOT NULL THEN 'estimated' ELSE 'unknown' END,usd,
            (x->>'tokens')::bigint,(x->>'success')::boolean,
            CASE WHEN rn=1 THEN data->>'outcome' END,
            CASE WHEN rn=1 THEN (data->'feedback'->>'accepted')::boolean END,
            CASE WHEN rn=1 THEN (data->>'elapsed_ms')::bigint END,
            jsonb_build_object('basis','retained trace','reason',
                CASE WHEN usd IS NULL AND x->>'subscription' IS DISTINCT FROM 'true'
                     THEN 'No historical charge recorded' END)
        FROM numbered ON CONFLICT DO NOTHING;
        INSERT INTO costbucket(owner,span,bucket)
            SELECT DISTINCT owner, span, floor(created/span)::bigint*span
            FROM costcall CROSS JOIN (VALUES(3600),(86400)) AS spans(span);

        CREATE FUNCTION invalidate_cost_buckets() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO costbucket(owner,span,bucket)
                VALUES(NEW.owner,3600,floor(NEW.created/3600)::bigint*3600),
                      (NEW.owner,86400,floor(NEW.created/86400)::bigint*86400)
            ON CONFLICT(owner,span,bucket) DO UPDATE SET data=NULL WHERE costbucket.data IS NOT NULL;
            RETURN NEW;
        END $$;
        CREATE TRIGGER invalidate_cost AFTER INSERT OR UPDATE ON costcall
            FOR EACH ROW EXECUTE FUNCTION invalidate_cost_buckets();
    """)


def downgrade():
    op.execute("""
        DROP TABLE costbucket, coststatement, costadjustment, costperiod, costbudget, costcall;
        DROP FUNCTION invalidate_cost_buckets();
    """)
