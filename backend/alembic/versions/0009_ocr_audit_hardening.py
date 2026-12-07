"""OCR audit hardening: job purpose tracking and multi-report unique index.

Revision ID: 0009_ocr_audit_hardening
Revises: 0008_ocr_hardening
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_ocr_audit_hardening"
down_revision: str | Sequence[str] | None = "0008_ocr_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "document_processing_jobs",
        sa.Column(
            "purpose",
            sa.String(length=100),
            server_default="clinical_review",
            nullable=False,
        ),
    )

    op.drop_index("uq_laboratory_reports_doc_org", table_name="laboratory_reports")
    op.create_index(
        "uq_laboratory_reports_doc_org_code",
        "laboratory_reports",
        ["document_id", "organization_id", "report_code"],
        unique=True,
        postgresql_where=sa.text("document_id IS NOT NULL"),
        sqlite_where=sa.text("document_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_laboratory_reports_doc_org_code", table_name="laboratory_reports")
    op.create_index(
        "uq_laboratory_reports_doc_org",
        "laboratory_reports",
        ["document_id", "organization_id"],
        unique=True,
        postgresql_where=sa.text("document_id IS NOT NULL"),
        sqlite_where=sa.text("document_id IS NOT NULL"),
    )
    op.drop_column("document_processing_jobs", "purpose")
