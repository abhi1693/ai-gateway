"""Expire unattributed background Responses and preserve successful setup."""

from alembic import op
from sqlalchemy import text

revision = "006"
down_revision = "005"


def _expire_background_copies():
    # Pre-004 background Responses have no reliable origin once a chat is
    # deleted. The encrypted binding cannot be relabelled with an author.
    # Walk the primary key in bounded batches, including cancelled/queued work.
    connection = op.get_bind()
    first = connection.scalar(text("SELECT min(id) FROM inferencejob"))
    batch = text("""
        WITH batch AS (
            SELECT id FROM inferencejob WHERE id >= :first ORDER BY id LIMIT 10000
        ), expired AS (
            UPDATE inferencejob SET status='expired', request=NULL, response=NULL,
                group_id=NULL, ticket=NULL, lease_until=NULL, provider_error=NULL,
                finished=coalesce(finished,extract(epoch FROM now())),
                expires=extract(epoch FROM now())
            WHERE id BETWEEN :first AND (SELECT max(id) FROM batch)
              AND playground_author IS NULL AND group_id='resp_bg_' || id
        )
        SELECT min(id) FROM inferencejob WHERE id > (SELECT max(id) FROM batch)
    """)
    while first is not None:
        first = connection.scalar(batch, {"first": first})


def upgrade():
    _expire_background_copies()
    # An insert-only marker avoids modifying the workspace configuration row
    # during settlement. Its lifetime follows the workspace, not the ledger.
    op.execute("""
        CREATE TABLE workspaceanswer (
            owner character varying PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE
        )
    """)
    op.execute("""
        CREATE FUNCTION record_workspace_answer() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO workspaceanswer(owner) VALUES (NEW.owner) ON CONFLICT DO NOTHING;
            RETURN NULL;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER workspace_answer AFTER INSERT OR UPDATE OF success ON costcall
        FOR EACH ROW WHEN (NEW.success IS TRUE) EXECUTE FUNCTION record_workspace_answer()
    """)
    # Preserve the previous setup state once. Legacy daily rollups older than
    # the 35-day detail window have no success flag. New rollups never qualify.
    op.execute("""
        INSERT INTO workspaceanswer(owner)
        SELECT id FROM workspace w WHERE
            EXISTS (SELECT 1 FROM costcall c WHERE c.owner=w.id AND c.success)
            OR EXISTS (SELECT 1 FROM costbucket b WHERE b.owner=w.id AND b.span=86400
                AND b.bucket < (floor(extract(epoch FROM now())/86400)-35)*86400)
        ON CONFLICT DO NOTHING
    """)


def downgrade():
    raise RuntimeError("Expired background responses cannot be restored")
