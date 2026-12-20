"""Custom UTC intervals and optional provider qualification for model limits."""

from alembic import op

revision = "029"
down_revision = "028"


def upgrade():
    op.execute("""
        ALTER TABLE costbudget
          DROP CONSTRAINT costbudget_period_check,
          DROP CONSTRAINT costbudget_identity_owner_scope_subject_period_key,
          ADD COLUMN period_count integer NOT NULL DEFAULT 1,
          ADD COLUMN provider varchar,
          ADD CONSTRAINT costbudget_provider_check CHECK (
           provider IS NULL OR (scope='model' AND provider <> '')),
          ADD CONSTRAINT costbudget_period_check CHECK (
            (period='hour' AND period_count BETWEEN 1 AND 840) OR
            (period='day' AND period_count BETWEEN 1 AND 365) OR
            (period='month' AND period_count BETWEEN 1 AND 12)),
          ADD CONSTRAINT costbudget_target_interval UNIQUE NULLS NOT DISTINCT
            (identity,owner,scope,subject,provider,period,period_count);
    """)


def downgrade():
    # Never broaden, delete or silently retime an active policy on downgrade.
    op.execute("""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM costbudget WHERE
            period_count <> 1 OR period='hour' OR provider IS NOT NULL) THEN
            RAISE EXCEPTION 'Remove custom intervals and provider-qualified model budgets before downgrading';
          END IF;
        END $$;
        ALTER TABLE costbudget
          DROP CONSTRAINT costbudget_period_check,
          DROP CONSTRAINT costbudget_provider_check,
          DROP CONSTRAINT costbudget_target_interval,
          DROP COLUMN period_count, DROP COLUMN provider,
          ADD CHECK (period IN ('day','month')),
          ADD UNIQUE NULLS NOT DISTINCT (identity,owner,scope,subject,period);
    """)
