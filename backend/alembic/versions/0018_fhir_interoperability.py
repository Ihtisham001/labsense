"""Add fhir_export_records table for Milestone 06B HL7 FHIR R4 export tracking."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0018_fhir_interoperability"
down_revision: str | Sequence[str] | None = "0017_prod_security_gap_closure"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "fhir_export_records",
        sa.Column("export_identifier", sa.String(length=64), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by_role", sa.String(length=48), nullable=False),
        sa.Column("scope_mode", sa.String(length=32), nullable=False),
        sa.Column("purpose", sa.String(length=64), nullable=False),
        sa.Column("fhir_version", sa.String(length=16), nullable=False),
        sa.Column("resource_type", sa.String(length=48), nullable=False),
        sa.Column("target_resource_id", sa.String(length=128), nullable=True),
        sa.Column("bundle_type", sa.String(length=24), nullable=True),
        sa.Column("resource_count", sa.Integer(), nullable=False),
        sa.Column("observation_count", sa.Integer(), nullable=False),
        sa.Column("unmapped_terminology_count", sa.Integer(), nullable=False),
        sa.Column("validation_status", sa.String(length=32), nullable=False),
        sa.Column("validation_error_count", sa.Integer(), nullable=False),
        sa.Column("validation_warning_count", sa.Integer(), nullable=False),
        sa.Column(
            "summary_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=False),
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
    )
    op.create_index(
        "ix_fhir_exports_export_identifier",
        "fhir_export_records",
        ["export_identifier"],
        unique=True,
    )
    op.create_index("ix_fhir_exports_patient_id", "fhir_export_records", ["patient_id"])
    op.create_index("ix_fhir_exports_organization_id", "fhir_export_records", ["organization_id"])
    op.create_index(
        "ix_fhir_exports_requested_by_user_id",
        "fhir_export_records",
        ["requested_by_user_id"],
    )
    op.create_index(
        "ix_fhir_exports_patient_exported",
        "fhir_export_records",
        ["patient_id", "exported_at"],
    )
    op.create_index(
        "ix_fhir_exports_org_patient_exported",
        "fhir_export_records",
        ["organization_id", "patient_id", "exported_at"],
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'labsense_app') THEN
                    GRANT SELECT, INSERT, UPDATE, DELETE
                        ON TABLE fhir_export_records TO labsense_app;
                END IF;
            END
            $$;
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'labsense_app') THEN
                    REVOKE ALL ON TABLE fhir_export_records FROM labsense_app;
                END IF;
            END
            $$;
            """
        )
    op.drop_index("ix_fhir_exports_org_patient_exported", table_name="fhir_export_records")
    op.drop_index("ix_fhir_exports_patient_exported", table_name="fhir_export_records")
    op.drop_index("ix_fhir_exports_requested_by_user_id", table_name="fhir_export_records")
    op.drop_index("ix_fhir_exports_organization_id", table_name="fhir_export_records")
    op.drop_index("ix_fhir_exports_patient_id", table_name="fhir_export_records")
    op.drop_index("ix_fhir_exports_export_identifier", table_name="fhir_export_records")
    op.drop_table("fhir_export_records")
