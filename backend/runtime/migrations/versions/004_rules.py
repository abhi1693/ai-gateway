"""Preserve disabled models as explicit workspace access rules."""

import sqlalchemy as sa
from alembic import op

revision = "004"
down_revision = "003"


def convert(source, target, transform):
    table = sa.table(
        "workspace", sa.column("id", sa.String), sa.column(source, sa.JSON)
    )
    conn = op.get_bind()
    for owner, data in conn.execute(sa.select(table.c.id, table.c[source])).all():
        mapped = {provider: transform(values) for provider, values in data.items()}
        conn.execute(table.update().where(table.c.id == owner).values({source: mapped}))
    op.alter_column("workspace", source, new_column_name=target)


def upgrade():
    convert("disabled", "rules", lambda models: dict.fromkeys(models, False))


def downgrade():
    convert(
        "rules",
        "disabled",
        lambda models: [m for m, enabled in models.items() if not enabled],
    )
