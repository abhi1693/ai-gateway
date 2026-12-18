"""Deny pre-upgrade credentials whose issuance provenance cannot be established."""

import sqlalchemy as sa
from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    # Never backfill from the current owner. A previous token could have been
    # created before the workspace was claimed. Remove its digest on upgrade.
    op.add_column("apitoken", sa.Column("issued_to", sa.String(64), nullable=True))
    op.execute("DELETE FROM apitoken WHERE issued_to IS NULL")
    workspace = sa.table(
        "workspace", sa.column("id", sa.String), sa.column("config", sa.JSON)
    )
    conn = op.get_bind()
    for owner, config in conn.execute(
        sa.select(workspace.c.id, workspace.c.config)
    ).all():
        if config.get("cert") or config.get("key"):
            raise RuntimeError(
                "Move TLS termination to the ingress before removing server TLS settings"
            )
        config.pop("cert", None)
        config.pop("key", None)
        for project in config.get("projects", {}).values():
            project.pop("token_file", None)
        for item in [
            *config.get("accounts", {}).values(),
            *config.get("providers", {}).values(),
        ]:
            for field in ("api_key_file", "ca_file"):
                if item.get(field):
                    raise RuntimeError(
                        "Migrate legacy provider file references before upgrading"
                    )
                item.pop(field, None)
        conn.execute(
            workspace.update().where(workspace.c.id == owner).values(config=config)
        )


def downgrade():
    op.drop_column("apitoken", "issued_to")
