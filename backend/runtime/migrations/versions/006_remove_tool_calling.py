"""Retire client tool permissions without changing independent feature settings."""

import sqlalchemy as sa
from alembic import op

revision = "006"
down_revision = "005"


def upgrade():
    table = sa.table(
        "workspace",
        sa.column("id", sa.String),
        sa.column("config", sa.JSON),
        sa.column("revision", sa.Integer),
    )
    conn = op.get_bind()
    for owner, config in conn.execute(
        sa.select(table.c.id, table.c.config).with_for_update()
    ):
        changed = False

        def clean(mapping):
            nonlocal changed
            for name, flags in list(mapping.items()):
                if "tools" in flags:
                    del flags["tools"]
                    changed = True
                    if not flags:
                        del mapping[name]

        clean(config.get("pool_features", {}))
        for policy in config.get("features", {}).values():
            clean(policy.get("models", {}))
            if "tools" in policy.get("defaults", {}):
                del policy["defaults"]["tools"]
                changed = True
        if changed:
            conn.execute(
                table.update()
                .where(table.c.id == owner)
                .values(config=config, revision=table.c.revision + 1)
            )


def downgrade():
    # Older versions default to allowing tools. Reverting could widen permissions.
    raise RuntimeError("Restore a pre-migration backup to downgrade tool permissions")
