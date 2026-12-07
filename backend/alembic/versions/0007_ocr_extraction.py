"""Add OCR document processing jobs, extracted candidates, and TestResult candidate linkage.

Revision ID: 0007_ocr_extraction
Revises: 0006_medical_documents
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_ocr_extraction"
down_revision: str | Sequence[str] | None = "0006_medical_documents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_processing_jobs",
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("organization_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("patient_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column(
            "processing_stage",
            sa.String(length=64),
            server_default="queued",
            nullable=False,
        ),
        sa.Column("extraction_method", sa.String(length=32), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("extracted_text", sa.Text(), nullable=True),
        sa.Column(
            "extracted_pages_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message_safe", sa.String(length=255), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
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
        sa.ForeignKeyConstraint(["document_id"], ["medical_documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["patient_id"], ["patients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_document_processing_jobs_document_id",
        "document_processing_jobs",
        ["document_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_processing_jobs_organization_id",
        "document_processing_jobs",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_processing_jobs_patient_id",
        "document_processing_jobs",
        ["patient_id"],
        unique=False,
    )
    op.create_index(
        "ix_document_processing_jobs_status",
        "document_processing_jobs",
        ["status"],
        unique=False,
    )
    op.create_index(
        "ix_doc_proc_jobs_doc_created",
        "document_processing_jobs",
        ["document_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "uq_doc_proc_jobs_active_document",
        "document_processing_jobs",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
        sqlite_where=sa.text("status IN ('queued', 'running')"),
    )

    op.create_table(
        "extracted_lab_candidates",
        sa.Column("processing_job_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("document_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("organization_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("patient_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("test_name_original", sa.String(length=200), nullable=False),
        sa.Column("normalized_test_name", sa.String(length=200), nullable=True),
        sa.Column("result_value_original", sa.String(length=200), nullable=False),
        sa.Column("is_numeric", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("numeric_value", sa.Numeric(precision=12, scale=4), nullable=True),
        sa.Column("unit_original", sa.String(length=64), nullable=True),
        sa.Column("reference_range_original", sa.String(length=160), nullable=True),
        sa.Column("printed_flag", sa.String(length=48), nullable=True),
        sa.Column("specimen", sa.String(length=80), nullable=True),
        sa.Column("collection_date", sa.String(length=64), nullable=True),
        sa.Column("page_number", sa.Integer(), server_default="1", nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("extraction_confidence", sa.Numeric(precision=5, scale=4), nullable=False),
        sa.Column("needs_review", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("review_status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("reviewed_by_user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejection_reason", sa.String(length=500), nullable=True),
        sa.Column("confirmed_test_result_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["processing_job_id"], ["document_processing_jobs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["document_id"], ["medical_documents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["patient_id"], ["patients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_extracted_lab_candidates_processing_job_id",
        "extracted_lab_candidates",
        ["processing_job_id"],
        unique=False,
    )
    op.create_index(
        "ix_extracted_lab_candidates_document_id",
        "extracted_lab_candidates",
        ["document_id"],
        unique=False,
    )
    op.create_index(
        "ix_extracted_lab_candidates_organization_id",
        "extracted_lab_candidates",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_extracted_lab_candidates_patient_id",
        "extracted_lab_candidates",
        ["patient_id"],
        unique=False,
    )
    op.create_index(
        "ix_extracted_lab_candidates_review_status",
        "extracted_lab_candidates",
        ["review_status"],
        unique=False,
    )
    op.create_index(
        "ix_extracted_candidates_doc_org_page",
        "extracted_lab_candidates",
        ["document_id", "organization_id", "page_number", "created_at"],
        unique=False,
    )

    op.alter_column(
        "test_results",
        "parameter_id",
        existing_type=sa.Uuid(as_uuid=True),
        nullable=True,
    )
    op.alter_column(
        "test_results",
        "unit",
        existing_type=sa.String(length=32),
        type_=sa.String(length=64),
        nullable=False,
    )
    op.add_column(
        "test_results",
        sa.Column("source_candidate_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.add_column(
        "test_results",
        sa.Column("reference_range_text", sa.String(length=160), nullable=True),
    )
    op.add_column(
        "test_results",
        sa.Column("printed_flag", sa.String(length=48), nullable=True),
    )
    op.add_column(
        "test_results",
        sa.Column("page_number", sa.Integer(), nullable=True),
    )
    op.add_column(
        "test_results",
        sa.Column("approved_by_user_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.add_column(
        "test_results",
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint(
        "uq_test_results_source_candidate_id", "test_results", ["source_candidate_id"]
    )
    op.create_foreign_key(
        "fk_test_results_source_candidate_id",
        "test_results",
        "extracted_lab_candidates",
        ["source_candidate_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_test_results_approved_by_user_id",
        "test_results",
        "users",
        ["approved_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_extracted_lab_candidates_confirmed_test_result_id",
        "extracted_lab_candidates",
        "test_results",
        ["confirmed_test_result_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_extracted_lab_candidates_confirmed_test_result_id",
        "extracted_lab_candidates",
        type_="foreignkey",
    )
    op.drop_constraint("fk_test_results_approved_by_user_id", "test_results", type_="foreignkey")
    op.drop_constraint("fk_test_results_source_candidate_id", "test_results", type_="foreignkey")
    op.drop_constraint("uq_test_results_source_candidate_id", "test_results", type_="unique")
    op.drop_column("test_results", "approved_at")
    op.drop_column("test_results", "approved_by_user_id")
    op.drop_column("test_results", "page_number")
    op.drop_column("test_results", "printed_flag")
    op.drop_column("test_results", "reference_range_text")
    op.drop_column("test_results", "source_candidate_id")
    op.alter_column(
        "test_results",
        "unit",
        existing_type=sa.String(length=64),
        type_=sa.String(length=32),
        nullable=False,
    )
    op.alter_column(
        "test_results", "parameter_id", existing_type=sa.Uuid(as_uuid=True), nullable=False
    )

    op.drop_index("ix_extracted_candidates_doc_org_page", table_name="extracted_lab_candidates")
    op.drop_index(
        "ix_extracted_lab_candidates_review_status", table_name="extracted_lab_candidates"
    )
    op.drop_index("ix_extracted_lab_candidates_patient_id", table_name="extracted_lab_candidates")
    op.drop_index(
        "ix_extracted_lab_candidates_organization_id", table_name="extracted_lab_candidates"
    )
    op.drop_index("ix_extracted_lab_candidates_document_id", table_name="extracted_lab_candidates")
    op.drop_index(
        "ix_extracted_lab_candidates_processing_job_id", table_name="extracted_lab_candidates"
    )
    op.drop_table("extracted_lab_candidates")

    op.drop_index("uq_doc_proc_jobs_active_document", table_name="document_processing_jobs")
    op.drop_index("ix_doc_proc_jobs_doc_created", table_name="document_processing_jobs")
    op.drop_index("ix_document_processing_jobs_status", table_name="document_processing_jobs")
    op.drop_index("ix_document_processing_jobs_patient_id", table_name="document_processing_jobs")
    op.drop_index(
        "ix_document_processing_jobs_organization_id", table_name="document_processing_jobs"
    )
    op.drop_index("ix_document_processing_jobs_document_id", table_name="document_processing_jobs")
    op.drop_table("document_processing_jobs")
