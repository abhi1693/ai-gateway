"""Make organizations the owner of workspaces and account settings.

Each existing sign-in becomes a personal organization with the same key, so
workspaces, budgets, cache settings and tokens stay in place.
"""

from alembic import op
from sqlalchemy import text

revision = "004"
down_revision = "003"


def _assign_chat_authors():
    # The migration connection has a five-second statement timeout. Walk the
    # primary key in bounded ranges inside the same Alembic transaction.
    connection = op.get_bind()
    first = connection.scalar(text("SELECT min(id) FROM playgroundchat"))
    batch = text("""
        WITH batch AS (
            SELECT id FROM playgroundchat WHERE id >= :first ORDER BY id LIMIT 10000
        ), assigned AS (
            UPDATE playgroundchat c SET author = w.identity
            FROM workspace w
            WHERE c.id BETWEEN :first AND (SELECT max(id) FROM batch)
              AND w.id = c.owner AND w.identity IS NOT NULL
        )
        SELECT min(id) FROM playgroundchat WHERE id > (SELECT max(id) FROM batch)
    """)
    # Even a range containing only unmanaged workspaces must advance.
    while first is not None:
        first = connection.scalar(batch, {"first": first})


def upgrade():
    op.execute("""
CREATE TABLE organization (
    id character varying(64) PRIMARY KEY,
    public_id character varying(32) NOT NULL UNIQUE,
    name character varying(80) NOT NULL,
    personal boolean NOT NULL,
    created bigint NOT NULL
);
    """)
    op.execute("""
CREATE TABLE membership (
    organization character varying(64) NOT NULL
        REFERENCES organization(id) ON DELETE CASCADE,
    identity character varying(64) NOT NULL,
    public_id character varying(32) NOT NULL UNIQUE,
    role character varying(16) NOT NULL
        CHECK (role IN ('owner', 'admin', 'member', 'billing')),
    name character varying(120),
    email character varying(254),
    created bigint NOT NULL,
    PRIMARY KEY (organization, identity)
);
    """)
    op.execute("CREATE INDEX membership_identity ON membership(identity)")
    op.execute("""
CREATE TABLE invitation (
    id character varying(32) PRIMARY KEY,
    digest character varying(64) NOT NULL UNIQUE,
    organization character varying(64) NOT NULL
        REFERENCES organization(id) ON DELETE CASCADE,
    inviter character varying(64) NOT NULL,
    role character varying(16) NOT NULL
        CHECK (role IN ('owner', 'admin', 'member', 'billing')),
    email character varying(254),
    created bigint NOT NULL,
    expires bigint NOT NULL
);
    """)
    op.execute("CREATE INDEX invitation_organization ON invitation(organization)")
    op.execute("""
CREATE TABLE auditevent (
    position bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id character varying(32) NOT NULL UNIQUE,
    organization character varying(64) NOT NULL REFERENCES organization(id),
    created bigint NOT NULL,
    actor_id character varying(32) NOT NULL,
    actor character varying(120),
    action character varying(48) NOT NULL,
    target_id text NOT NULL,
    label text,
    workspace_id character varying(64),
    before text,
    after text
);
    """)
    op.execute("CREATE INDEX auditevent_organization ON auditevent(organization, position DESC)")
    # Costs outlive their workspace, so there is no foreign key to it.
    op.execute("""
CREATE TABLE retainedcost (
    workspace_id character varying(64) NOT NULL,
    span integer NOT NULL CHECK (span IN (3600, 86400)),
    bucket bigint NOT NULL,
    organization character varying(64) NOT NULL REFERENCES organization(id),
    workspace_name character varying(80) NOT NULL,
    deleted bigint NOT NULL,
    data jsonb NOT NULL,
    PRIMARY KEY (workspace_id, span, bucket)
);
    """)
    op.execute(
        "CREATE INDEX retainedcost_organization ON retainedcost(organization, bucket)"
    )
    op.execute("""
INSERT INTO organization(id, public_id, name, personal, created)
SELECT w.identity, replace(gen_random_uuid()::text, '-', ''),
       coalesce(nullif(btrim(p.label), ''), 'Personal'), true,
       coalesce(min(w.registered_at), extract(epoch FROM now())::bigint)
FROM workspace w LEFT JOIN accountprofile p ON p.identity = w.identity
WHERE w.identity IS NOT NULL GROUP BY w.identity, p.label;
    """)
    op.execute("""
INSERT INTO membership(organization, identity, public_id, role, created)
SELECT id, id, replace(gen_random_uuid()::text, '-', ''), 'owner', created
FROM organization;
    """)
    op.execute("""
ALTER TABLE workspace ADD CONSTRAINT workspace_organization_fkey
    FOREIGN KEY (identity) REFERENCES organization(id);
    """)
    op.execute("ALTER TABLE playgroundchat ADD COLUMN author character varying(64)")
    _assign_chat_authors()
    # Background Responses also have a copy outside the conversation.
    # Ordinary token jobs keep their existing ownership and payload binding.
    op.execute("ALTER TABLE inferencejob ADD COLUMN playground_author character varying(64)")


def downgrade():
    raise RuntimeError("Shared organizations have no single-user equivalent")
