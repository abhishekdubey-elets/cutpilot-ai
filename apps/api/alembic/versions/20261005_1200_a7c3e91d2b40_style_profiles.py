"""style profiles (Edit Like This)

Revision ID: a7c3e91d2b40
Revises: ecdce09f08c9
Create Date: 2026-10-05 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7c3e91d2b40"
down_revision: str | None = "ecdce09f08c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "style_profiles",
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("source_asset_id", sa.Uuid(), nullable=True),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("source_filename", sa.String(length=512), nullable=False),
        sa.Column("source_duration", sa.Float(), nullable=True),
        sa.Column("profile", JSON, nullable=False),
        sa.Column("metrics", JSON, nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["source_asset_id"], ["media_assets.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_style_profiles_owner_id"), "style_profiles", ["owner_id"])
    op.create_index(op.f("ix_style_profiles_project_id"), "style_profiles", ["project_id"])
    op.create_index(
        op.f("ix_style_profiles_source_asset_id"), "style_profiles", ["source_asset_id"]
    )
    op.create_index(op.f("ix_style_profiles_status"), "style_profiles", ["status"])


def downgrade() -> None:
    op.drop_index(op.f("ix_style_profiles_status"), table_name="style_profiles")
    op.drop_index(op.f("ix_style_profiles_source_asset_id"), table_name="style_profiles")
    op.drop_index(op.f("ix_style_profiles_project_id"), table_name="style_profiles")
    op.drop_index(op.f("ix_style_profiles_owner_id"), table_name="style_profiles")
    op.drop_table("style_profiles")
