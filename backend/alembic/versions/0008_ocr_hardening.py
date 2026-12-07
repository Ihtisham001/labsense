"""Add OCR vs parser confidence separation, review_notes, and unique report-per-document index.

Revision ID: 0008_ocr_hardening
Revises: 0007_ocr_extraction
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_ocr_hardening"
down_revision: str | Sequence[str] | None = "0007_ocr_extraction"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "extracted_lab_candidates",
        sa.Column("ocr_confidence", sa.Numeric(precision=5, scale=4), nullable=True),
    )
    op.add_column(
        "extracted_lab_candidates",
        sa.Column(
            "parser_confidence",
            sa.Numeric(precision=5, scale=4),
            server_default="0.0000",
            nullable=False,
        ),
    )
    op.add_column(
        "extracted_lab_candidates",
        sa.Column("review_notes", sa.String(length=255), nullable=True),
    )
    op.execute("UPDATE extracted_lab_candidates SET parser_confidence = extraction_confidence")

    op.create_index(
        "uq_laboratory_reports_doc_org",
        "laboratory_reports",
        ["document_id", "organization_id"],
        unique=True,
        postgresql_where=sa.text("document_id IS NOT NULL"),
        sqlite_where=sa.text("document_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_laboratory_reports_doc_org", table_name="laboratory_reports")
    op.drop_column("extracted_lab_candidates", "review_notes")
    op.drop_column("extracted_lab_candidates", "parser_confidence")
    op.drop_column("extracted_lab_candidates", "ocr_confidence")
