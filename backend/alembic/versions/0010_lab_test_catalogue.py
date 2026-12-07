"""Add Laboratory Test Catalogue tables, alias/unit/conversion provenance, and seed data.

Revision ID: 0010_lab_test_catalogue
Revises: 0009_ocr_audit_hardening
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core.test_catalogue_seed import ensure_catalogue_seeded

revision: str = "0010_lab_test_catalogue"
down_revision: str | Sequence[str] | None = "0009_ocr_audit_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Extend canonical test_parameters without inventing reference ranges.
    op.add_column(
        "test_parameters",
        sa.Column("category_slug", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "test_parameters",
        sa.Column("loinc_code", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "test_parameters",
        sa.Column(
            "value_type",
            sa.String(length=24),
            server_default="numeric",
            nullable=False,
        ),
    )
    op.add_column(
        "test_parameters",
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
    )
    op.create_index("ix_test_parameters_category_slug", "test_parameters", ["category_slug"])

    # 2. Create alias, unit, conversion rule, and lab-specific reference interval tables.
    op.create_table(
        "test_parameter_aliases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("parameter_id", sa.Uuid(), nullable=False),
        sa.Column("alias_name", sa.String(length=160), nullable=False),
        sa.Column("normalized_alias", sa.String(length=160), nullable=False),
        sa.Column("is_ambiguous", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("match_priority", sa.Integer(), server_default="100", nullable=False),
        sa.Column("notes", sa.String(length=255), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["parameter_id"], ["test_parameters.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_test_parameter_aliases_parameter_id", "test_parameter_aliases", ["parameter_id"]
    )
    op.create_index(
        "ix_test_parameter_aliases_normalized_alias",
        "test_parameter_aliases",
        ["normalized_alias"],
    )
    op.create_index(
        "uq_test_param_alias_param_norm",
        "test_parameter_aliases",
        ["parameter_id", "normalized_alias"],
        unique=True,
    )

    op.create_table(
        "lab_units",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("dimension", sa.String(length=48), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_lab_units_code", "lab_units", ["code"], unique=True)
    op.create_index("ix_lab_units_dimension", "lab_units", ["dimension"])

    op.create_table(
        "unit_conversion_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("parameter_id", sa.Uuid(), nullable=False),
        sa.Column("from_unit", sa.String(length=64), nullable=False),
        sa.Column("to_unit", sa.String(length=64), nullable=False),
        sa.Column("multiplier", sa.Numeric(precision=18, scale=8), nullable=False),
        sa.Column(
            "offset_value",
            sa.Numeric(precision=18, scale=8),
            server_default="0",
            nullable=False,
        ),
        sa.Column("formula_description", sa.String(length=255), nullable=False),
        sa.Column("scientific_basis", sa.String(length=255), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["parameter_id"], ["test_parameters.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_unit_conversion_rules_parameter_id", "unit_conversion_rules", ["parameter_id"]
    )
    op.create_index(
        "uq_unit_conv_param_from_to",
        "unit_conversion_rules",
        ["parameter_id", "from_unit", "to_unit"],
        unique=True,
    )

    op.create_table(
        "lab_reference_intervals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("parameter_id", sa.Uuid(), nullable=False),
        sa.Column("laboratory_name", sa.String(length=180), nullable=False),
        sa.Column("unit", sa.String(length=64), nullable=False),
        sa.Column(
            "interval_type",
            sa.String(length=40),
            server_default="lab_reference_interval",
            nullable=False,
        ),
        sa.Column("sex_applicability", sa.String(length=24), server_default="all", nullable=False),
        sa.Column("age_min_years", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("age_max_years", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("reference_low", sa.Numeric(precision=12, scale=4), nullable=True),
        sa.Column("reference_high", sa.Numeric(precision=12, scale=4), nullable=True),
        sa.Column("reference_text", sa.String(length=200), nullable=True),
        sa.Column("source_note", sa.String(length=500), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["parameter_id"], ["test_parameters.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_lab_reference_intervals_organization_id",
        "lab_reference_intervals",
        ["organization_id"],
    )
    op.create_index(
        "ix_lab_reference_intervals_parameter_id",
        "lab_reference_intervals",
        ["parameter_id"],
    )
    op.create_index(
        "ix_lab_ref_intervals_org_param",
        "lab_reference_intervals",
        ["organization_id", "parameter_id"],
    )

    # 3. Extend extracted_lab_candidates for canonical suggestions & explicit confirmation.
    op.add_column(
        "extracted_lab_candidates",
        sa.Column("suggested_parameter_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "extracted_lab_candidates",
        sa.Column(
            "mapping_status",
            sa.String(length=32),
            server_default="unmapped",
            nullable=False,
        ),
    )
    op.add_column(
        "extracted_lab_candidates",
        sa.Column("mapping_confidence", sa.Numeric(precision=5, scale=4), nullable=True),
    )
    op.add_column(
        "extracted_lab_candidates",
        sa.Column("mapping_rationale", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "extracted_lab_candidates",
        sa.Column("mapped_parameter_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "extracted_lab_candidates",
        sa.Column("mapped_by_user_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "extracted_lab_candidates",
        sa.Column("mapped_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "extracted_lab_candidates",
        sa.Column(
            "convert_to_standard_unit",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_extracted_lab_candidates_suggested_parameter_id",
        "extracted_lab_candidates",
        ["suggested_parameter_id"],
    )
    op.create_index(
        "ix_extracted_lab_candidates_mapped_parameter_id",
        "extracted_lab_candidates",
        ["mapped_parameter_id"],
    )
    op.create_foreign_key(
        "fk_extracted_candidates_suggested_parameter_id",
        "extracted_lab_candidates",
        "test_parameters",
        ["suggested_parameter_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_extracted_candidates_mapped_parameter_id",
        "extracted_lab_candidates",
        "test_parameters",
        ["mapped_parameter_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_extracted_candidates_mapped_by_user_id",
        "extracted_lab_candidates",
        "users",
        ["mapped_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # 4. Extend test_results for original + standardized value & unit conversion provenance.
    op.add_column(
        "test_results",
        sa.Column("original_value_text", sa.String(length=200), nullable=True),
    )
    op.add_column(
        "test_results",
        sa.Column("original_numeric_value", sa.Numeric(precision=12, scale=4), nullable=True),
    )
    op.add_column(
        "test_results",
        sa.Column("original_unit", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "test_results",
        sa.Column(
            "standardized_numeric_value", sa.Numeric(precision=12, scale=4), nullable=True
        ),
    )
    op.add_column(
        "test_results",
        sa.Column("standardized_unit", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "test_results",
        sa.Column(
            "unit_conversion_applied",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.add_column(
        "test_results",
        sa.Column(
            "conversion_provenance_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
    )
    op.add_column(
        "test_results",
        sa.Column("lab_reference_interval_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_test_results_lab_reference_interval_id",
        "test_results",
        "lab_reference_intervals",
        ["lab_reference_interval_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # 5. Seed canonical units, tests, aliases, and conversion rules idempotently.
    bind = op.get_bind()
    if not op.get_context().as_sql:
        with Session(bind=bind) as session:
            ensure_catalogue_seeded(session)
            session.commit()


def downgrade() -> None:
    op.drop_constraint(
        "fk_test_results_lab_reference_interval_id", "test_results", type_="foreignkey"
    )
    op.drop_column("test_results", "lab_reference_interval_id")
    op.drop_column("test_results", "conversion_provenance_json")
    op.drop_column("test_results", "unit_conversion_applied")
    op.drop_column("test_results", "standardized_unit")
    op.drop_column("test_results", "standardized_numeric_value")
    op.drop_column("test_results", "original_unit")
    op.drop_column("test_results", "original_numeric_value")
    op.drop_column("test_results", "original_value_text")

    op.drop_constraint(
        "fk_extracted_candidates_mapped_by_user_id",
        "extracted_lab_candidates",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_extracted_candidates_mapped_parameter_id",
        "extracted_lab_candidates",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_extracted_candidates_suggested_parameter_id",
        "extracted_lab_candidates",
        type_="foreignkey",
    )
    op.drop_index(
        "ix_extracted_lab_candidates_mapped_parameter_id",
        table_name="extracted_lab_candidates",
    )
    op.drop_index(
        "ix_extracted_lab_candidates_suggested_parameter_id",
        table_name="extracted_lab_candidates",
    )
    op.drop_column("extracted_lab_candidates", "convert_to_standard_unit")
    op.drop_column("extracted_lab_candidates", "mapped_at")
    op.drop_column("extracted_lab_candidates", "mapped_by_user_id")
    op.drop_column("extracted_lab_candidates", "mapped_parameter_id")
    op.drop_column("extracted_lab_candidates", "mapping_rationale")
    op.drop_column("extracted_lab_candidates", "mapping_confidence")
    op.drop_column("extracted_lab_candidates", "mapping_status")
    op.drop_column("extracted_lab_candidates", "suggested_parameter_id")

    op.drop_index("ix_lab_ref_intervals_org_param", table_name="lab_reference_intervals")
    op.drop_index(
        "ix_lab_reference_intervals_parameter_id", table_name="lab_reference_intervals"
    )
    op.drop_index(
        "ix_lab_reference_intervals_organization_id", table_name="lab_reference_intervals"
    )
    op.drop_table("lab_reference_intervals")

    op.drop_index("uq_unit_conv_param_from_to", table_name="unit_conversion_rules")
    op.drop_index("ix_unit_conversion_rules_parameter_id", table_name="unit_conversion_rules")
    op.drop_table("unit_conversion_rules")

    op.drop_index("ix_lab_units_dimension", table_name="lab_units")
    op.drop_index("ix_lab_units_code", table_name="lab_units")
    op.drop_table("lab_units")

    op.drop_index("uq_test_param_alias_param_norm", table_name="test_parameter_aliases")
    op.drop_index(
        "ix_test_parameter_aliases_normalized_alias", table_name="test_parameter_aliases"
    )
    op.drop_index("ix_test_parameter_aliases_parameter_id", table_name="test_parameter_aliases")
    op.drop_table("test_parameter_aliases")

    op.drop_index("ix_test_parameters_category_slug", table_name="test_parameters")
    op.drop_column("test_parameters", "is_active")
    op.drop_column("test_parameters", "value_type")
    op.drop_column("test_parameters", "loinc_code")
    op.drop_column("test_parameters", "category_slug")
