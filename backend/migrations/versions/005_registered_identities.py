"""Keep a registered sign-in independent of its organization memberships."""

from alembic import op

revision = "005"
down_revision = "004"


def upgrade():
    op.execute("""
CREATE TABLE registeredidentity (
    identity character varying(64) PRIMARY KEY
);
    """)
    # A workspace belongs to an organization. Only a membership identifies
    # the person. Ignore workspaces reserved before a person has registered.
    op.execute("""
INSERT INTO registeredidentity(identity)
SELECT DISTINCT m.identity FROM membership m
WHERE EXISTS (
    SELECT 1 FROM workspace w
    WHERE w.identity = m.organization AND w.registered_at IS NOT NULL
);
    """)


def downgrade():
    raise RuntimeError("Downgrading would lose registrations without an organization")
