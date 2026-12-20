"""Versioned public catalog and anonymous closed-hour provider measurements."""

from alembic import op

revision = "023"
down_revision = "022"


def upgrade():
    op.execute("""
        DELETE FROM publicfeed WHERE key='models.dev';
        ALTER TABLE workspace ADD COLUMN connection_ids jsonb NOT NULL DEFAULT '{}'::jsonb;
        CREATE FUNCTION keep_connection_ids() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            SELECT coalesce(jsonb_object_agg(k, coalesce(NEW.connection_ids->>k,
                replace(gen_random_uuid()::text,'-',''))),'{}'::jsonb)
            INTO NEW.connection_ids
            FROM jsonb_object_keys(coalesce(NEW.config::jsonb->'accounts','{}'::jsonb)
                                 || coalesce(NEW.config::jsonb->'providers','{}'::jsonb)) AS n(k);
            RETURN NEW;
        END $$;
        CREATE TRIGGER workspace_connection_ids BEFORE INSERT OR UPDATE OF config ON workspace
            FOR EACH ROW EXECUTE FUNCTION keep_connection_ids();
        UPDATE workspace SET config=config;
        CREATE TABLE catalogrevision (
            id text PRIMARY KEY,
            published bigint NOT NULL,
            model_count int NOT NULL,
            offering_count int NOT NULL
        );
        CREATE TABLE catalogstate (
            singleton boolean PRIMARY KEY CHECK (singleton),
            revision text NOT NULL REFERENCES catalogrevision,
            checked bigint NOT NULL,
            failed bigint,
            pinned boolean NOT NULL DEFAULT false
        );
        CREATE TABLE catalogprovider (
            revision text REFERENCES catalogrevision ON DELETE CASCADE,
            id text NOT NULL,
            name text NOT NULL,
            profile jsonb NOT NULL,
            PRIMARY KEY(revision, id)
        );
        CREATE TABLE catalogmodel (
            revision text REFERENCES catalogrevision ON DELETE CASCADE,
            id text NOT NULL,
            canonical_id text,
            name text NOT NULL,
            description text NOT NULL,
            family text,
            released text,
            PRIMARY KEY(revision, id),
            UNIQUE(revision, canonical_id)
        );
        CREATE TABLE catalogoffering (
            revision text NOT NULL,
            id text NOT NULL,
            provider text NOT NULL,
            model_id text NOT NULL,
            channel text NOT NULL,
            upstream_id text NOT NULL,
            source text NOT NULL,
            reviewed text NOT NULL,
            hints jsonb NOT NULL,
            facts jsonb NOT NULL,
            PRIMARY KEY(revision, id),
            UNIQUE(revision, provider, channel, upstream_id),
            FOREIGN KEY(revision, provider) REFERENCES catalogprovider ON DELETE CASCADE,
            FOREIGN KEY(revision, model_id) REFERENCES catalogmodel ON DELETE CASCADE
        );
        CREATE INDEX catalogoffering_model ON catalogoffering(revision, model_id);
        CREATE TABLE catalogpending (bucket bigint PRIMARY KEY);
        CREATE FUNCTION flag_catalog_hour() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (TG_OP <> 'INSERT' AND OLD.data->'live'->'offerings' <> '[]'::jsonb)
                OR (TG_OP <> 'DELETE' AND NEW.data->'live'->'offerings' <> '[]'::jsonb) THEN
                INSERT INTO catalogpending VALUES (coalesce(NEW.bucket,OLD.bucket))
                    ON CONFLICT(bucket) DO UPDATE SET bucket=excluded.bucket;
            END IF;
            RETURN NULL;
        END $$;
        CREATE TRIGGER catalog_hour_changed AFTER INSERT OR UPDATE OF data OR DELETE ON monitorhour
            FOR EACH ROW EXECUTE FUNCTION flag_catalog_hour();
        CREATE TABLE cataloghour (
            bucket bigint NOT NULL,
            provider text NOT NULL,
            model_id text NOT NULL,
            offering text NOT NULL,
            operation text NOT NULL,
            role text NOT NULL,
            calls bigint NOT NULL,
            successes bigint NOT NULL,
            duration_ms bigint NOT NULL,
            histogram bigint[] NOT NULL,
            refreshed bigint NOT NULL,
            PRIMARY KEY(bucket, provider, model_id, offering, operation, role)
        );
    """)


def downgrade():
    op.execute("DROP TRIGGER catalog_hour_changed ON monitorhour")
    op.execute("DROP FUNCTION flag_catalog_hour()")
    op.drop_table("catalogpending")
    op.execute("DROP TRIGGER workspace_connection_ids ON workspace")
    op.execute("DROP FUNCTION keep_connection_ids()")
    op.drop_column("workspace", "connection_ids")
    op.execute(
        "DROP TABLE cataloghour,catalogoffering,catalogmodel,catalogprovider,catalogstate,catalogrevision"
    )
