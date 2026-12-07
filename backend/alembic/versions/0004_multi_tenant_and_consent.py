"""Add multi-tenant organizations, memberships, patient-org links, and consent lifecycle fields.

Revision ID: 0004_multi_tenant_and_consent
Revises: 0003_auth_hardening
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_multi_tenant_and_consent"
down_revision: str | Sequence[str] | None = "0003_auth_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=180), nullable=False),
        sa.Column("organization_type", sa.String(length=32), nullable=False),
        sa.Column("registration_identifier", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizations")),
        sa.UniqueConstraint(
            "registration_identifier", name=op.f("uq_organizations_registration_identifier")
        ),
    )

    op.create_table(
        "organization_memberships",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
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
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_organization_memberships_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_organization_memberships_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organization_memberships")),
        sa.UniqueConstraint("user_id", "organization_id", name="uq_org_memberships_user_org"),
    )
    op.create_index(
        op.f("ix_organization_memberships_user_id"),
        "organization_memberships",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_organization_memberships_organization_id"),
        "organization_memberships",
        ["organization_id"],
        unique=False,
    )

    op.create_table(
        "patient_organizations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("external_patient_reference", sa.String(length=128), nullable=True),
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
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_patient_organizations_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"],
            ["patients.id"],
            name=op.f("fk_patient_organizations_patient_id_patients"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_patient_organizations")),
        sa.UniqueConstraint("patient_id", "organization_id", name="uq_patient_orgs_patient_org"),
        sa.UniqueConstraint(
            "organization_id",
            "external_patient_reference",
            name="uq_patient_orgs_org_external_ref",
        ),
    )
    op.create_index(
        op.f("ix_patient_organizations_patient_id"),
        "patient_organizations",
        ["patient_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patient_organizations_organization_id"),
        "patient_organizations",
        ["organization_id"],
        unique=False,
    )

    op.add_column("patient_consents", sa.Column("organization_id", sa.Uuid(), nullable=True))
    op.add_column("patient_consents", sa.Column("recorded_by_user_id", sa.Uuid(), nullable=True))
    op.add_column("patient_consents", sa.Column("revoked_by_user_id", sa.Uuid(), nullable=True))
    op.add_column(
        "patient_consents", sa.Column("policy_version", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "patient_consents",
        sa.Column(
            "audit_metadata",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
    )
    op.create_index(
        op.f("ix_patient_consents_organization_id"),
        "patient_consents",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patient_consents_recorded_by_user_id"),
        "patient_consents",
        ["recorded_by_user_id"],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_patient_consents_organization_id_organizations"),
        "patient_consents",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_patient_consents_recorded_by_user_id_users"),
        "patient_consents",
        "users",
        ["recorded_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_patient_consents_revoked_by_user_id_users"),
        "patient_consents",
        "users",
        ["revoked_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("medical_documents", sa.Column("organization_id", sa.Uuid(), nullable=True))
    op.create_index(
        op.f("ix_medical_documents_organization_id"),
        "medical_documents",
        ["organization_id"],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_medical_documents_organization_id_organizations"),
        "medical_documents",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.add_column("laboratory_reports", sa.Column("organization_id", sa.Uuid(), nullable=True))
    op.create_index(
        op.f("ix_laboratory_reports_organization_id"),
        "laboratory_reports",
        ["organization_id"],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_laboratory_reports_organization_id_organizations"),
        "laboratory_reports",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.add_column("audit_logs", sa.Column("organization_id", sa.Uuid(), nullable=True))
    op.create_index(
        op.f("ix_audit_logs_organization_id"), "audit_logs", ["organization_id"], unique=False
    )
    op.create_foreign_key(
        op.f("fk_audit_logs_organization_id_organizations"),
        "audit_logs",
        "organizations",
        ["organization_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_audit_logs_organization_id_organizations"), "audit_logs", type_="foreignkey"
    )
    op.drop_index(op.f("ix_audit_logs_organization_id"), table_name="audit_logs")
    op.drop_column("audit_logs", "organization_id")

    op.drop_constraint(
        op.f("fk_laboratory_reports_organization_id_organizations"),
        "laboratory_reports",
        type_="foreignkey",
    )
    op.drop_index(op.f("ix_laboratory_reports_organization_id"), table_name="laboratory_reports")
    op.drop_column("laboratory_reports", "organization_id")

    op.drop_constraint(
        op.f("fk_medical_documents_organization_id_organizations"),
        "medical_documents",
        type_="foreignkey",
    )
    op.drop_index(op.f("ix_medical_documents_organization_id"), table_name="medical_documents")
    op.drop_column("medical_documents", "organization_id")

    op.drop_constraint(
        op.f("fk_patient_consents_revoked_by_user_id_users"),
        "patient_consents",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_patient_consents_recorded_by_user_id_users"),
        "patient_consents",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_patient_consents_organization_id_organizations"),
        "patient_consents",
        type_="foreignkey",
    )
    op.drop_index(op.f("ix_patient_consents_recorded_by_user_id"), table_name="patient_consents")
    op.drop_index(op.f("ix_patient_consents_organization_id"), table_name="patient_consents")
    op.drop_column("patient_consents", "audit_metadata")
    op.drop_column("patient_consents", "policy_version")
    op.drop_column("patient_consents", "revoked_by_user_id")
    op.drop_column("patient_consents", "recorded_by_user_id")
    op.drop_column("patient_consents", "organization_id")

    op.drop_table("patient_organizations")
    op.drop_table("organization_memberships")
    op.drop_table("organizations")
