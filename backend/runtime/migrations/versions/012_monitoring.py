"""Private delivery metadata, hourly aggregates and worker health."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "012"
down_revision = "011"


def upgrade():
    op.add_column("requestlog", sa.Column("monitor", JSONB))
    op.add_column("requestlog", sa.Column("delivery", JSONB))
    op.create_index(
        "ix_requests_timeline", "requestlog", ["owner", "created", "trace_id"]
    )
    op.create_table(
        "monitorhour",
        sa.Column(
            "owner",
            sa.String,
            sa.ForeignKey("workspace.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("bucket", sa.BigInteger, nullable=False),
        sa.Column("data", JSONB),
        sa.Column("refreshed", sa.BigInteger),
        sa.PrimaryKeyConstraint("owner", "bucket"),
    )
    op.create_index(
        "ix_monitor_pending",
        "monitorhour",
        ["bucket"],
        postgresql_where=sa.text("data IS NULL"),
    )
    op.create_table(
        "workerstatus",
        sa.Column("name", sa.String, primary_key=True),
        sa.Column("heartbeat", sa.BigInteger, nullable=False),
        sa.Column("cleanup", sa.BigInteger, nullable=False),
        sa.Column("interrupted", sa.BigInteger, nullable=False),
    )
    op.execute("""
        INSERT INTO monitorhour (owner, bucket)
        SELECT DISTINCT owner, floor(created/3600)::bigint * 3600 FROM requestlog
    """)
    # Current hours are always read live. An open hour gets one marker,
    # never a counter updated under every admission lock. Lock the same
    # marker as the worker for backfills, late ratings and cascading deletes.
    op.execute("""
        CREATE FUNCTION invalidate_monitor_hour() RETURNS trigger LANGUAGE plpgsql AS $$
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
        CREATE TRIGGER requests_hour AFTER INSERT OR UPDATE OF data, delivery OR DELETE
        ON requestlog FOR EACH ROW EXECUTE FUNCTION invalidate_monitor_hour()
    """)


def downgrade():
    op.execute("DROP TRIGGER requests_hour ON requestlog")
    op.execute("DROP FUNCTION invalidate_monitor_hour()")
    op.drop_table("workerstatus")
    op.drop_table("monitorhour")
    op.drop_index("ix_requests_timeline", table_name="requestlog")
    op.drop_column("requestlog", "delivery")
    op.drop_column("requestlog", "monitor")
