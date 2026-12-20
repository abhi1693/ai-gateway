"""An OIDC identity owns named workspaces. Preserve every existing owner ID."""

import sqlalchemy as sa
from alembic import op

revision = "020"
down_revision = "019"


def upgrade():
    op.add_column(
        "workspace",
        sa.Column(
            "name", sa.String(80), nullable=False, server_default="Default workspace"
        ),
    )
    op.add_column(
        "workspace",
        sa.Column("description", sa.String(500), nullable=False, server_default=""),
    )
    op.add_column(
        "workspace",
        sa.Column("is_default", sa.Boolean, nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "workspace",
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    )
    op.create_index(
        "ux_workspace_default",
        "workspace",
        ["identity"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )
    op.create_index(
        "ux_workspace_name",
        "workspace",
        ["identity", sa.text("lower(name)")],
        unique=True,
    )
    op.drop_constraint("workspace_identity_key", "workspace", type_="unique")
    op.drop_constraint("apitoken_owner_fkey", "apitoken", type_="foreignkey")
    op.create_foreign_key(
        "apitoken_owner_fkey",
        "apitoken",
        "workspace",
        ["owner"],
        ["id"],
        ondelete="CASCADE",
    )
    # Session cookies identify an account. A workspace is selected per request.
    op.execute(
        "UPDATE browser SET data = (data::jsonb - 'owner')::json WHERE data::jsonb ? 'owner'"
    )


def downgrade():
    # Refuse to discard any additional workspaces when returning to a single owner.
    op.create_unique_constraint("workspace_identity_key", "workspace", ["identity"])
    op.drop_constraint("apitoken_owner_fkey", "apitoken", type_="foreignkey")
    op.create_foreign_key(
        "apitoken_owner_fkey", "apitoken", "workspace", ["owner"], ["id"]
    )
    op.execute("DELETE FROM browser WHERE data::jsonb ? 'identity'")
    op.drop_index("ux_workspace_name", table_name="workspace")
    op.drop_index("ux_workspace_default", table_name="workspace")
    for column in ("version", "is_default", "description", "name"):
        op.drop_column("workspace", column)
