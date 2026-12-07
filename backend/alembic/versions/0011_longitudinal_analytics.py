"""Add composite longitudinal biomarker query indexes on laboratory_reports and test_results.

Revision ID: 0011_longitudinal_analytics
Revises: 0010_lab_test_catalogue
Create Date: 2026-12-08
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011_longitudinal_analytics"
down_revision: str | Sequence[str] | None = "0010_lab_test_catalogue"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_lab_reports_patient_org_dates",
        "laboratory_reports",
        ["patient_id", "organization_id", "collected_at", "reported_at", "created_at"],
    )
    op.create_index(
        "ix_test_results_param_verified_approved",
        "test_results",
        ["parameter_id", "is_verified", "approved_at"],
    )
    op.create_index(
        "ix_test_results_report_param_verified",
        "test_results",
        ["report_id", "parameter_id", "is_verified"],
    )


def downgrade() -> None:
    op.drop_index("ix_test_results_report_param_verified", table_name="test_results")
    op.drop_index("ix_test_results_param_verified_approved", table_name="test_results")
    op.drop_index("ix_lab_reports_patient_org_dates", table_name="laboratory_reports")
