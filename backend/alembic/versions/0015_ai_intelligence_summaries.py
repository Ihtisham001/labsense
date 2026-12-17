"""Add ai_lab_summaries table for Milestone 05C grounded AI intelligence summaries."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0015_ai_intelligence_summaries"
down_revision: str | Sequence[str] | None = "0014_ocr_transactional_outbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_lab_summaries",
        sa.Column("summary_identifier", sa.String(length=64), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by_role", sa.String(length=48), nullable=False),
        sa.Column("scope_mode", sa.String(length=32), nullable=False),
        sa.Column("purpose", sa.String(length=64), nullable=False),
        sa.Column("category_slug", sa.String(length=64), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("provider_name", sa.String(length=64), nullable=False),
        sa.Column("model_name", sa.String(length=120), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("input_digest_sha256", sa.String(length=64), nullable=False),
        sa.Column("measurement_count", sa.Integer(), nullable=False),
        sa.Column("biomarker_count", sa.Integer(), nullable=False),
        sa.Column("flag_count", sa.Integer(), nullable=False),
        sa.Column(
            "source_result_ids_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "source_references_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column(
            "summary_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retention_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint("summary_identifier"),
    )
    op.create_index(
        "ix_ai_lab_summaries_summary_identifier",
        "ai_lab_summaries",
        ["summary_identifier"],
        unique=True,
    )
    op.create_index(
        "ix_ai_lab_summaries_patient_id",
        "ai_lab_summaries",
        ["patient_id"],
        unique=False,
    )
    op.create_index(
        "ix_ai_lab_summaries_organization_id",
        "ai_lab_summaries",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_ai_lab_summaries_requested_by_user_id",
        "ai_lab_summaries",
        ["requested_by_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_ai_lab_summaries_deleted_at",
        "ai_lab_summaries",
        ["deleted_at"],
        unique=False,
    )
    op.create_index(
        "ix_ai_lab_summaries_patient_gen",
        "ai_lab_summaries",
        ["patient_id", "generated_at"],
        unique=False,
    )
    op.create_index(
        "ix_ai_lab_summaries_org_patient_gen",
        "ai_lab_summaries",
        ["organization_id", "patient_id", "generated_at"],
        unique=False,
    )
    op.create_index(
        "ix_ai_lab_summaries_retention",
        "ai_lab_summaries",
        ["retention_expires_at", "deleted_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_ai_lab_summaries_retention", table_name="ai_lab_summaries")
    op.drop_index("ix_ai_lab_summaries_org_patient_gen", table_name="ai_lab_summaries")
    op.drop_index("ix_ai_lab_summaries_patient_gen", table_name="ai_lab_summaries")
    op.drop_index("ix_ai_lab_summaries_deleted_at", table_name="ai_lab_summaries")
    op.drop_index("ix_ai_lab_summaries_requested_by_user_id", table_name="ai_lab_summaries")
    op.drop_index("ix_ai_lab_summaries_organization_id", table_name="ai_lab_summaries")
    op.drop_index("ix_ai_lab_summaries_patient_id", table_name="ai_lab_summaries")
    op.drop_index("ix_ai_lab_summaries_summary_identifier", table_name="ai_lab_summaries")
    op.drop_table("ai_lab_summaries")
