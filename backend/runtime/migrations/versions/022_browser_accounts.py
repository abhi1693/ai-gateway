"""Keep authenticated sessions, including their original expiry, as a single sign-in."""

from alembic import op

revision = "022"
down_revision = "021"


def upgrade():
    op.execute("""
        WITH existing AS MATERIALIZED (
            SELECT digest, replace(gen_random_uuid()::text, '-', '') AS handle
            FROM browser WHERE data::jsonb ? 'identity'
        )
        UPDATE browser b
           SET data = ((b.data::jsonb - 'identity' - 'name' - 'email') ||
               jsonb_build_object(
                  'active', e.handle,
                  'accounts', jsonb_build_object(e.handle, jsonb_build_object(
                      'identity', b.data->>'identity',
                      'name', b.data->>'name',
                      'email', b.data->>'email',
                      'expires', b.expires))))::json
          FROM existing e WHERE b.digest = e.digest
    """)


def downgrade():
    # A browser with multiple sign-ins must authenticate again on downgrade.
    op.execute("DELETE FROM browser WHERE data::jsonb ? 'accounts'")
