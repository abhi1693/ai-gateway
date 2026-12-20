"""Workspace-owned, encrypted Playground conversations and immutable runs."""

from alembic import op

revision = "024"
down_revision = "023"


def upgrade():
    op.execute("""
        CREATE TABLE playgroundchat (
            id varchar PRIMARY KEY,
            owner varchar NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
            title bytea NOT NULL, updated double precision NOT NULL,
            head varchar NOT NULL, turns integer NOT NULL
        );
        CREATE INDEX playground_history ON playgroundchat(owner, updated DESC, id DESC);

        CREATE TABLE playgroundmessage (
            id varchar PRIMARY KEY,
            chat varchar NOT NULL REFERENCES playgroundchat(id) ON DELETE CASCADE,
            content bytea NOT NULL
        );
        CREATE INDEX playground_messages ON playgroundmessage(chat);

        CREATE TABLE playgroundturn (
            id varchar PRIMARY KEY,
            chat varchar NOT NULL REFERENCES playgroundchat(id) ON DELETE CASCADE,
            number integer NOT NULL, token_id varchar NOT NULL,
            created double precision NOT NULL, status varchar NOT NULL,
            request bytea NOT NULL, response bytea, duration_ms integer,
            first_token_ms integer, http_status integer, request_id varchar, trace_id varchar,
            UNIQUE(chat, number)
        );
    """)


def downgrade():
    op.execute("DROP TABLE playgroundturn, playgroundmessage, playgroundchat")
