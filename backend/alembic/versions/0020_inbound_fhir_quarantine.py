"""Add controlled inbound FHIR quarantine tables and integration inbound settings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020_inbound_fhir_quarantine"
down_revision: str | None = "0019_external_fhir_integrations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "external_fhir_integrations",
        sa.Column(
            "inbound_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "external_fhir_integrations",
        sa.Column("encrypted_inbound_signing_secret", sa.Text(), nullable=True),
    )

    op.create_table(
        "inbound_fhir_ingestion_jobs",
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
        sa.Column("ingestion_identifier", sa.String(length=64), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("submitted_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("submission_auth_mode", sa.String(length=32), nullable=False),
        sa.Column("request_nonce_hash", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key_hash", sa.String(length=64), nullable=True),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("payload_size_bytes", sa.Integer(), nullable=False),
        sa.Column("quarantine_storage_provider", sa.String(length=48), nullable=False),
        sa.Column("quarantine_storage_bucket", sa.String(length=128), nullable=False),
        sa.Column("quarantine_object_key", sa.String(length=255), nullable=False),
        sa.Column("fhir_version", sa.String(length=24), nullable=False),
        sa.Column("root_resource_type", sa.String(length=48), nullable=False),
        sa.Column("bundle_type", sa.String(length=24), nullable=True),
        sa.Column("resource_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("validation_valid", sa.Boolean(), nullable=False),
        sa.Column("validation_error_count", sa.Integer(), nullable=False),
        sa.Column("validation_warning_count", sa.Integer(), nullable=False),
        sa.Column(
            "validation_summary_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("celery_task_id", sa.String(length=128), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_category", sa.String(length=64), nullable=True),
        sa.Column("last_error_message_safe", sa.String(length=500), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("validated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retention_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("quarantine_purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["integration_id"], ["external_fhir_integrations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["submitted_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ingestion_identifier"),
        sa.UniqueConstraint("quarantine_object_key"),
    )
    op.create_index(
        "ix_inbound_fhir_jobs_org_created",
        "inbound_fhir_ingestion_jobs",
        ["organization_id", "created_at"],
    )
    op.create_index(
        "ix_inbound_fhir_jobs_status_org",
        "inbound_fhir_ingestion_jobs",
        ["organization_id", "status"],
    )
    op.create_index(
        op.f("ix_inbound_fhir_ingestion_jobs_organization_id"),
        "inbound_fhir_ingestion_jobs",
        ["organization_id"],
    )
    op.create_index(
        op.f("ix_inbound_fhir_ingestion_jobs_integration_id"),
        "inbound_fhir_ingestion_jobs",
        ["integration_id"],
    )
    op.create_index(
        "uq_inbound_fhir_job_nonce",
        "inbound_fhir_ingestion_jobs",
        ["integration_id", "request_nonce_hash"],
        unique=True,
        postgresql_where=sa.text("request_nonce_hash IS NOT NULL"),
    )
    op.create_index(
        "uq_inbound_fhir_job_idempotency",
        "inbound_fhir_ingestion_jobs",
        ["integration_id", "idempotency_key_hash"],
        unique=True,
        postgresql_where=sa.text("idempotency_key_hash IS NOT NULL"),
    )

    op.create_table(
        "inbound_fhir_quarantine_items",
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
        sa.Column("ingestion_job_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("resource_type", sa.String(length=48), nullable=False),
        sa.Column("external_resource_id", sa.String(length=128), nullable=True),
        sa.Column("external_identifier_system", sa.String(length=255), nullable=True),
        sa.Column("external_identifier_value", sa.String(length=160), nullable=True),
        sa.Column("external_version_id", sa.String(length=64), nullable=True),
        sa.Column("source_resource_hash", sa.String(length=64), nullable=False),
        sa.Column("encrypted_resource_json", sa.Text(), nullable=True),
        sa.Column("matched_patient_id", sa.Uuid(), nullable=True),
        sa.Column("patient_match_status", sa.String(length=48), nullable=False),
        sa.Column(
            "patient_match_notes_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column(
            "consent_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("duplicate_status", sa.String(length=48), nullable=False),
        sa.Column("conflicting_test_result_id", sa.Uuid(), nullable=True),
        sa.Column(
            "conflict_summary_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("raw_code_system", sa.String(length=255), nullable=True),
        sa.Column("raw_code", sa.String(length=96), nullable=True),
        sa.Column("raw_display_name", sa.String(length=200), nullable=True),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_report_reference", sa.String(length=160), nullable=True),
        sa.Column("raw_value_numeric", sa.Numeric(precision=12, scale=4), nullable=True),
        sa.Column("raw_value_text", sa.String(length=200), nullable=True),
        sa.Column("raw_unit", sa.String(length=64), nullable=True),
        sa.Column("reference_low", sa.Numeric(precision=12, scale=4), nullable=True),
        sa.Column("reference_high", sa.Numeric(precision=12, scale=4), nullable=True),
        sa.Column("reference_range_text", sa.String(length=160), nullable=True),
        sa.Column("printed_flag", sa.String(length=48), nullable=True),
        sa.Column("mapped_parameter_id", sa.Uuid(), nullable=True),
        sa.Column("mapping_status", sa.String(length=32), nullable=False),
        sa.Column("mapping_confidence", sa.Numeric(precision=5, scale=4), nullable=True),
        sa.Column("validation_status", sa.String(length=32), nullable=False),
        sa.Column(
            "validation_issues_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column(
            "provenance_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("review_status", sa.String(length=32), nullable=False),
        sa.Column("reviewed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_notes", sa.String(length=500), nullable=True),
        sa.Column("rejection_reason", sa.String(length=500), nullable=True),
        sa.Column("approved_test_result_id", sa.Uuid(), nullable=True),
        sa.Column("approved_report_id", sa.Uuid(), nullable=True),
        sa.Column("approved_document_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["approved_document_id"], ["medical_documents.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["approved_report_id"], ["laboratory_reports.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["approved_test_result_id"], ["test_results.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["conflicting_test_result_id"], ["test_results.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_job_id"], ["inbound_fhir_ingestion_jobs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["integration_id"], ["external_fhir_integrations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["mapped_parameter_id"], ["test_parameters.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["matched_patient_id"], ["patients.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_inbound_fhir_quarantine_items_ingestion_job_id"),
        "inbound_fhir_quarantine_items",
        ["ingestion_job_id"],
    )
    op.create_index(
        op.f("ix_inbound_fhir_quarantine_items_organization_id"),
        "inbound_fhir_quarantine_items",
        ["organization_id"],
    )
    op.create_index(
        op.f("ix_inbound_fhir_quarantine_items_integration_id"),
        "inbound_fhir_quarantine_items",
        ["integration_id"],
    )
    op.create_index(
        op.f("ix_inbound_fhir_quarantine_items_matched_patient_id"),
        "inbound_fhir_quarantine_items",
        ["matched_patient_id"],
    )
    op.create_index(
        "ix_inbound_items_org_status",
        "inbound_fhir_quarantine_items",
        ["organization_id", "review_status", "created_at"],
    )
    op.create_index(
        "ix_inbound_items_ext_lookup",
        "inbound_fhir_quarantine_items",
        ["organization_id", "integration_id", "resource_type", "external_resource_id"],
    )
    op.create_index(
        "uq_inbound_item_approved_result",
        "inbound_fhir_quarantine_items",
        ["approved_test_result_id"],
        unique=True,
        postgresql_where=sa.text("approved_test_result_id IS NOT NULL"),
    )

    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'labsense_app') THEN
                    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
                        inbound_fhir_ingestion_jobs,
                        inbound_fhir_quarantine_items
                    TO labsense_app;
                END IF;
            END
            $$;
            """
        )
    )


def downgrade() -> None:
    op.drop_index("uq_inbound_item_approved_result", table_name="inbound_fhir_quarantine_items")
    op.drop_index("ix_inbound_items_ext_lookup", table_name="inbound_fhir_quarantine_items")
    op.drop_index("ix_inbound_items_org_status", table_name="inbound_fhir_quarantine_items")
    op.drop_index(
        op.f("ix_inbound_fhir_quarantine_items_matched_patient_id"),
        table_name="inbound_fhir_quarantine_items",
    )
    op.drop_index(
        op.f("ix_inbound_fhir_quarantine_items_integration_id"),
        table_name="inbound_fhir_quarantine_items",
    )
    op.drop_index(
        op.f("ix_inbound_fhir_quarantine_items_organization_id"),
        table_name="inbound_fhir_quarantine_items",
    )
    op.drop_index(
        op.f("ix_inbound_fhir_quarantine_items_ingestion_job_id"),
        table_name="inbound_fhir_quarantine_items",
    )
    op.drop_table("inbound_fhir_quarantine_items")

    op.drop_index("uq_inbound_fhir_job_idempotency", table_name="inbound_fhir_ingestion_jobs")
    op.drop_index("uq_inbound_fhir_job_nonce", table_name="inbound_fhir_ingestion_jobs")
    op.drop_index(
        op.f("ix_inbound_fhir_ingestion_jobs_integration_id"),
        table_name="inbound_fhir_ingestion_jobs",
    )
    op.drop_index(
        op.f("ix_inbound_fhir_ingestion_jobs_organization_id"),
        table_name="inbound_fhir_ingestion_jobs",
    )
    op.drop_index("ix_inbound_fhir_jobs_status_org", table_name="inbound_fhir_ingestion_jobs")
    op.drop_index("ix_inbound_fhir_jobs_org_created", table_name="inbound_fhir_ingestion_jobs")
    op.drop_table("inbound_fhir_ingestion_jobs")

    op.drop_column("external_fhir_integrations", "encrypted_inbound_signing_secret")
    op.drop_column("external_fhir_integrations", "inbound_enabled")
