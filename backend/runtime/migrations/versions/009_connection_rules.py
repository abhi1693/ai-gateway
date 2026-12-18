"""Materialize account-specific permissions and provider identifiers once."""

import sqlalchemy as sa
from alembic import op
from providers import definition

revision = "009"
down_revision = "008"


def upgrade():
    table = sa.table(
        "workspace",
        sa.column("id", sa.String),
        sa.column("rules", sa.JSON),
        sa.column("config", sa.JSON),
        sa.column("revision", sa.Integer),
    )
    conn = op.get_bind()
    for owner, rules, config in conn.execute(
        sa.select(table.c.id, table.c.rules, table.c.config).with_for_update()
    ):
        changed = False
        if "codex" in rules:
            shared = rules.pop("codex")
            for account in config["accounts"]:
                rules[account] = {**shared, **rules.get(account, {})}
            changed = True
        for provider in config["providers"].values():
            if not provider.get("oauth") and not provider.get("provider_id"):
                provider["provider_id"] = definition(provider["base_url"]).id
                changed = True
        if changed:
            conn.execute(
                table.update()
                .where(table.c.id == owner)
                .values(config=config, rules=rules, revision=table.c.revision + 1)
            )


def downgrade():
    # Per-connection rules and identifiers are already supported at revision 008.
    pass
