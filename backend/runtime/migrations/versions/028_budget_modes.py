"""Keep measured spend and enforcement while removing notification settings."""

from alembic import op

revision = "028"
down_revision = "027"


def upgrade():
    op.execute("""
        UPDATE costbudget SET mode='track', revision=revision+1 WHERE mode='alert';
        ALTER TABLE costbudget DROP CONSTRAINT costbudget_mode_check,
            ADD CHECK (mode IN ('track','enforce')), DROP COLUMN thresholds;
        ALTER TABLE costperiod DROP COLUMN alerts;
    """)


def downgrade():
    op.execute("""
        ALTER TABLE costbudget DROP CONSTRAINT costbudget_mode_check,
            ADD CHECK (mode IN ('track','alert','enforce')),
            ADD COLUMN thresholds jsonb NOT NULL DEFAULT '[80,90,100]'::jsonb;
        ALTER TABLE costperiod ADD COLUMN alerts jsonb NOT NULL DEFAULT '{}'::jsonb;
    """)
