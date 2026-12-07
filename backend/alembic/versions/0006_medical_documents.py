"""Extend medical_documents for Milestone 03B categories, status, and archival.

Revision ID: 0006_medical_documents
Revises: 0005_patient_onboarding
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_medical_documents"
down_revision: str | Sequence[str] | None = "0005_patient_onboarding"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "medical_documents",
        sa.Column(
            "document_category",
            sa.String(length=32),
            server_default="other",
            nullable=False,
        ),
    )
    op.add_column(
        "medical_documents",
        sa.Column("description", sa.String(length=1000), nullable=True),
    )
    op.add_column(
        "medical_documents",
        sa.Column("document_date", sa.Date(), nullable=True),
    )
    op.add_column(
        "medical_documents",
        sa.Column(
            "document_status",
            sa.String(length=24),
            server_default="active",
            nullable=False,
        ),
    )
    op.add_column(
        "medical_documents",
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "medical_documents",
        sa.Column("archived_by_user_id", sa.Uuid(as_uuid=True), nullable=True),
    )
    op.add_column(
        "medical_documents",
        sa.Column("archive_reason", sa.String(length=500), nullable=True),
    )

    op.execute(
        """
        UPDATE medical_documents
        SET document_category = CASE document_type
            WHEN 'lab_report' THEN 'laboratory_report'
            WHEN 'imaging_report' THEN 'radiology_report'
            WHEN 'prescription' THEN 'prescription'
            WHEN 'discharge_summary' THEN 'discharge_summary'
            ELSE 'other'
        END
        """
    )

    op.create_foreign_key(
        "fk_medical_documents_archived_by_user_id_users",
        "medical_documents",
        "users",
        ["archived_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_index(
        "ix_medical_documents_document_category",
        "medical_documents",
        ["document_category"],
        unique=False,
    )
    op.create_index(
        "ix_medical_documents_document_date",
        "medical_documents",
        ["document_date"],
        unique=False,
    )
    op.create_index(
        "ix_medical_documents_document_status",
        "medical_documents",
        ["document_status"],
        unique=False,
    )
    op.create_index(
        "ix_medical_documents_uploaded_by_user_id",
        "medical_documents",
        ["uploaded_by_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_medical_documents_org_patient_status_created",
        "medical_documents",
        ["organization_id", "patient_id", "document_status", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_medical_documents_patient_status_created",
        "medical_documents",
        ["patient_id", "document_status", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_medical_documents_patient_status_created", table_name="medical_documents")
    op.drop_index(
        "ix_medical_documents_org_patient_status_created", table_name="medical_documents"
    )
    op.drop_index("ix_medical_documents_uploaded_by_user_id", table_name="medical_documents")
    op.drop_index("ix_medical_documents_document_status", table_name="medical_documents")
    op.drop_index("ix_medical_documents_document_date", table_name="medical_documents")
    op.drop_index("ix_medical_documents_document_category", table_name="medical_documents")

    op.drop_constraint(
        "fk_medical_documents_archived_by_user_id_users",
        "medical_documents",
        type_="foreignkey",
    )

    op.drop_column("medical_documents", "archive_reason")
    op.drop_column("medical_documents", "archived_by_user_id")
    op.drop_column("medical_documents", "archived_at")
    op.drop_column("medical_documents", "document_status")
    op.drop_column("medical_documents", "document_date")
    op.drop_column("medical_documents", "description")
    op.drop_column("medical_documents", "document_category")
