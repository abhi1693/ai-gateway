"""Import legacy reset budgets once, before enabling PostgreSQL reservations."""

import re
import sqlite3
from contextlib import closing
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "008"
down_revision = "007"


def upgrade():
    attempts = op.create_table(
        "resetattempt",
        sa.Column(
            "owner",
            sa.String(64),
            sa.ForeignKey("workspace.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("key", sa.String(36), primary_key=True),
        sa.Column("account", sa.String(64), nullable=False),
        sa.Column("at", sa.BigInteger(), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
    )
    op.create_index("ix_resetattempt_owner_at", "resetattempt", ["owner", "at"])
    root = op.get_context().config.attributes.get("legacy_accounts")
    if root is None:
        return
    base = (Path(root) / ".workspaces").resolve()
    conn = op.get_bind()
    for owner in conn.scalars(sa.text("SELECT id FROM workspace")):
        if not re.fullmatch("[0-9a-f]{32}", owner):
            continue
        path = base / owner / "resets.sqlite"
        if path.resolve() != path:
            raise ValueError("Unsafe legacy ledger path")
        try:
            path.stat()
        except FileNotFoundError:
            continue
        # A missing or corrupt table must stop the upgrade, never reset a budget.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
            source.row_factory = sqlite3.Row
            for row in source.execute("SELECT account, at, key, outcome FROM attempts"):
                conn.execute(attempts.insert().values(owner=owner, **dict(row)))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM resetattempt")):
        raise RuntimeError("Cannot discard reset attempt history")
    op.drop_table("resetattempt")
