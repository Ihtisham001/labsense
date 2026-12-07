"""Add generated_reports table for Milestone 05A secure longitudinal PDF reports."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0012_longitudinal_reports"
down_revision: str | Sequence[str] | None = "0011_longitudinal_analytics"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "generated_reports",
        sa.Column("report_identifier", sa.String(length=64), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by_role", sa.String(length=48), nullable=False),
        sa.Column("scope_mode", sa.String(length=32), nullable=False),
        sa.Column("purpose", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("category_slug", sa.String(length=64), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("measurement_count", sa.Integer(), nullable=False),
        sa.Column("biomarker_count", sa.Integer(), nullable=False),
        sa.Column("unmapped_result_count", sa.Integer(), nullable=False),
        sa.Column("flag_count", sa.Integer(), nullable=False),
        sa.Column(
            "summary_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=120), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256_checksum", sa.String(length=64), nullable=False),
        sa.Column("storage_provider", sa.String(length=64), nullable=False),
        sa.Column("object_storage_bucket", sa.String(length=128), nullable=False),
        sa.Column("object_storage_key", sa.String(length=512), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["patient_id"], ["patients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("object_storage_key"),
    )
    op.create_index(
        "ix_generated_reports_report_identifier",
        "generated_reports",
        ["report_identifier"],
        unique=True,
    )
    op.create_index("ix_generated_reports_patient_id", "generated_reports", ["patient_id"])
    op.create_index(
        "ix_generated_reports_organization_id", "generated_reports", ["organization_id"]
    )
    op.create_index(
        "ix_generated_reports_requested_by_user_id",
        "generated_reports",
        ["requested_by_user_id"],
    )
    op.create_index(
        "ix_generated_reports_patient_gen",
        "generated_reports",
        ["patient_id", "generated_at"],
    )
    op.create_index(
        "ix_generated_reports_org_patient_gen",
        "generated_reports",
        ["organization_id", "patient_id", "generated_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_generated_reports_org_patient_gen", table_name="generated_reports")
    op.drop_index("ix_generated_reports_patient_gen", table_name="generated_reports")
    op.drop_index("ix_generated_reports_requested_by_user_id", table_name="generated_reports")
    op.drop_index("ix_generated_reports_organization_id", table_name="generated_reports")
    op.drop_index("ix_generated_reports_patient_id", table_name="generated_reports")
    op.drop_index("ix_generated_reports_report_identifier", table_name="generated_reports")
    op.drop_table("generated_reports")
