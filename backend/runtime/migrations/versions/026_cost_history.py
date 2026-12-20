"""Track the evidence horizon independently of log deletion."""

from alembic import op

revision = "026"
down_revision = "025"


def upgrade():
    op.execute("""
        CREATE TABLE costhistory(applied bigint NOT NULL);
        INSERT INTO costhistory VALUES(floor(extract(epoch from now()))::bigint);
        CREATE INDEX cost_provider ON costcall(owner,provider,created);
        CREATE INDEX cost_raw_cleanup ON costcall(created);
        CREATE INDEX cost_budget_scope ON costbudget(identity,owner);
        CREATE INDEX cost_job ON costcall(owner,job_id) WHERE job_id IS NOT NULL;
    """)


def downgrade():
    op.execute("""
        DROP INDEX cost_job,cost_budget_scope,cost_raw_cleanup,cost_provider;
        DROP TABLE costhistory;
    """)
