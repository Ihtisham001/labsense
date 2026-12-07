"""Extend patients profile fields and add patient_invitations table.

Revision ID: 0005_patient_onboarding
Revises: 0004_multi_tenant_and_consent
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_patient_onboarding"
down_revision: str | Sequence[str] | None = "0004_multi_tenant_and_consent"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("patients", "date_of_birth", existing_type=sa.Date(), nullable=True)
    op.alter_column("patients", "sex", existing_type=sa.String(length=24), nullable=True)

    op.add_column("patients", sa.Column("gender", sa.String(length=32), nullable=True))
    op.add_column("patients", sa.Column("phone_number", sa.String(length=32), nullable=True))
    op.add_column("patients", sa.Column("email", sa.String(length=255), nullable=True))
    op.add_column("patients", sa.Column("blood_group", sa.String(length=16), nullable=True))
    op.add_column("patients", sa.Column("address", sa.String(length=255), nullable=True))
    op.add_column("patients", sa.Column("city", sa.String(length=100), nullable=True))
    op.add_column("patients", sa.Column("state", sa.String(length=100), nullable=True))
    op.add_column("patients", sa.Column("postal_code", sa.String(length=24), nullable=True))
    op.add_column("patients", sa.Column("country", sa.String(length=100), nullable=True))
    op.add_column(
        "patients", sa.Column("emergency_contact_name", sa.String(length=160), nullable=True)
    )
    op.add_column(
        "patients", sa.Column("emergency_contact_phone", sa.String(length=32), nullable=True)
    )
    op.create_index(op.f("ix_patients_email"), "patients", ["email"], unique=False)
    op.create_index(op.f("ix_patients_phone_number"), "patients", ["phone_number"], unique=False)

    op.create_table(
        "patient_invitations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("invited_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("accepted_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("accepted_patient_id", sa.Uuid(), nullable=True),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("verification_code_hash", sa.String(length=64), nullable=False),
        sa.Column("delivery_channel", sa.String(length=16), nullable=False),
        sa.Column("invited_email", sa.String(length=255), nullable=True),
        sa.Column("invited_phone", sa.String(length=32), nullable=True),
        sa.Column("external_patient_reference", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("revocation_reason", sa.String(length=255), nullable=True),
        sa.Column(
            "verification_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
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
            ["accepted_by_user_id"],
            ["users.id"],
            name=op.f("fk_patient_invitations_accepted_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["accepted_patient_id"],
            ["patients.id"],
            name=op.f("fk_patient_invitations_accepted_patient_id_patients"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["invited_by_user_id"],
            ["users.id"],
            name=op.f("fk_patient_invitations_invited_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_patient_invitations_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["revoked_by_user_id"],
            ["users.id"],
            name=op.f("fk_patient_invitations_revoked_by_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_patient_invitations")),
    )
    op.create_index(
        op.f("ix_patient_invitations_organization_id"),
        "patient_invitations",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patient_invitations_token_hash"),
        "patient_invitations",
        ["token_hash"],
        unique=True,
    )
    op.create_index(
        op.f("ix_patient_invitations_invited_email"),
        "patient_invitations",
        ["invited_email"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patient_invitations_invited_phone"),
        "patient_invitations",
        ["invited_phone"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patient_invitations_status"),
        "patient_invitations",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_patient_invitations_expires_at"),
        "patient_invitations",
        ["expires_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("patient_invitations")
    op.drop_index(op.f("ix_patients_phone_number"), table_name="patients")
    op.drop_index(op.f("ix_patients_email"), table_name="patients")
    op.drop_column("patients", "emergency_contact_phone")
    op.drop_column("patients", "emergency_contact_name")
    op.drop_column("patients", "country")
    op.drop_column("patients", "postal_code")
    op.drop_column("patients", "state")
    op.drop_column("patients", "city")
    op.drop_column("patients", "address")
    op.drop_column("patients", "blood_group")
    op.drop_column("patients", "email")
    op.drop_column("patients", "phone_number")
    op.drop_column("patients", "gender")
    op.alter_column("patients", "sex", existing_type=sa.String(length=24), nullable=False)
    op.alter_column("patients", "date_of_birth", existing_type=sa.Date(), nullable=False)
