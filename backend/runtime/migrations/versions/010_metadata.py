"""Separate shared provider facts from private inventory and minute counters."""

import sqlalchemy as sa
from alembic import op

revision = "010"
down_revision = "009"


def upgrade():
    op.create_table(
        "publicfeed",
        sa.Column("key", sa.String, primary_key=True),
        sa.Column("checked", sa.BigInteger, nullable=False),
        sa.Column("data", sa.JSON, nullable=False),
    )
    for name in ("inventorysnapshot", "modeloverride", "modelminute"):
        fields = [
            sa.Column(
                "owner",
                sa.String,
                sa.ForeignKey("workspace.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("name", sa.String, primary_key=True),
        ]
        if name != "inventorysnapshot":
            fields.append(sa.Column("model", sa.String, primary_key=True))
        if name == "modelminute":
            fields.append(sa.Column("minute", sa.BigInteger, primary_key=True))
            fields.extend(
                sa.Column(k, sa.BigInteger, nullable=False)
                for k in (
                    "requests",
                    "success",
                    "timeouts",
                    "limited",
                    "duration",
                    "first_ms",
                    "first_count",
                    "input_tokens",
                    "output_tokens",
                    "samples",
                    "queue_ms",
                    "structured",
                    "valid",
                    "checked_schema",
                )
            )
        else:
            fields.extend(
                [
                    sa.Column("checked", sa.BigInteger, nullable=False),
                    sa.Column("data", sa.JSON, nullable=False),
                ]
            )
        op.create_table(name, *fields)
    op.create_index("ix_modelminute_minute", "modelminute", ["minute"])


def downgrade():
    for name in ("modelminute", "modeloverride", "inventorysnapshot", "publicfeed"):
        op.drop_table(name)
