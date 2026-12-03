"""Persist source import scan reports."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "source_import_scans"
down_revision = "knowledge_gaps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "source_import_scans",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("report", postgresql.JSONB(), nullable=False),
    )
    op.create_index(
        "ix_source_import_scans_organization_id",
        "source_import_scans",
        ["organization_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_source_import_scans_organization_id",
        table_name="source_import_scans",
    )
    op.drop_table("source_import_scans")
