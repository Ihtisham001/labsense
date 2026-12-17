"""Residual security hardening: report retention, tenant catalogue, audit TRUNCATE, MFA/phone."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0021_residual_security"
down_revision: str | Sequence[str] | None = "0020_inbound_fhir_quarantine"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()

    # 1. GeneratedReport retention, purge tracking, and legal-hold lifecycle
    op.add_column(
        "generated_reports",
        sa.Column("retention_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generated_reports",
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "generated_reports",
        sa.Column(
            "legal_hold",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "generated_reports",
        sa.Column("legal_hold_reason", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "generated_reports",
        sa.Column(
            "legal_hold_set_by_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "generated_reports",
        sa.Column(
            "storage_purge_status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'active'"),
        ),
    )
    op.add_column(
        "generated_reports",
        sa.Column(
            "storage_purge_attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "generated_reports",
        sa.Column("storage_purge_last_error", sa.String(length=255), nullable=True),
    )
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                "UPDATE generated_reports "
                "SET retention_expires_at = generated_at + INTERVAL '365 days' "
                "WHERE retention_expires_at IS NULL"
            )
        )
    op.create_index(
        "ix_generated_reports_retention_purge",
        "generated_reports",
        ["storage_purge_status", "retention_expires_at", "legal_hold"],
        unique=False,
    )

    # 2. Tenant-scoped laboratory catalogue separation & optimistic versioning
    op.add_column(
        "test_parameters",
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.add_column(
        "test_parameters",
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )
    op.create_index(
        "ix_test_parameters_organization_id",
        "test_parameters",
        ["organization_id"],
        unique=False,
    )
    op.drop_index("ix_test_parameters_code", table_name="test_parameters")
    op.create_index("ix_test_parameters_code", "test_parameters", ["code"], unique=False)
    op.create_index(
        "uq_test_parameters_global_code",
        "test_parameters",
        ["code"],
        unique=True,
        postgresql_where=sa.text("organization_id IS NULL"),
        sqlite_where=sa.text("organization_id IS NULL"),
    )
    op.create_index(
        "uq_test_parameters_org_code",
        "test_parameters",
        ["organization_id", "code"],
        unique=True,
        postgresql_where=sa.text("organization_id IS NOT NULL"),
        sqlite_where=sa.text("organization_id IS NOT NULL"),
    )

    op.add_column(
        "test_parameter_aliases",
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_test_parameter_aliases_organization_id",
        "test_parameter_aliases",
        ["organization_id"],
        unique=False,
    )
    op.drop_index("uq_test_param_alias_param_norm", table_name="test_parameter_aliases")
    op.create_index(
        "uq_test_param_alias_global_norm",
        "test_parameter_aliases",
        ["parameter_id", "normalized_alias"],
        unique=True,
        postgresql_where=sa.text("organization_id IS NULL"),
        sqlite_where=sa.text("organization_id IS NULL"),
    )
    op.create_index(
        "uq_test_param_alias_org_norm",
        "test_parameter_aliases",
        ["organization_id", "parameter_id", "normalized_alias"],
        unique=True,
        postgresql_where=sa.text("organization_id IS NOT NULL"),
        sqlite_where=sa.text("organization_id IS NOT NULL"),
    )

    op.create_table(
        "test_parameter_org_overrides",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "parameter_id",
            sa.Uuid(),
            sa.ForeignKey("test_parameters.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("custom_display_name", sa.String(length=160), nullable=True),
        sa.Column("custom_category", sa.String(length=80), nullable=True),
        sa.Column("preferred_unit", sa.String(length=32), nullable=True),
        sa.Column("notes", sa.String(length=255), nullable=True),
        sa.Column(
            "is_hidden",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "updated_by_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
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
        sa.PrimaryKeyConstraint("id", name=op.f("pk_test_parameter_org_overrides")),
    )
    op.create_index(
        "ix_test_parameter_org_overrides_organization_id",
        "test_parameter_org_overrides",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_test_parameter_org_overrides_parameter_id",
        "test_parameter_org_overrides",
        ["parameter_id"],
        unique=False,
    )
    op.create_index(
        "uq_test_param_org_override_org_param",
        "test_parameter_org_overrides",
        ["organization_id", "parameter_id"],
        unique=True,
    )

    # 3. MFA pending enrollment attempts & TTL
    op.add_column(
        "users",
        sa.Column(
            "mfa_pending_attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "users",
        sa.Column("mfa_pending_expires_at", sa.DateTime(timezone=True), nullable=True),
    )

    # 4. Patient phone verification state
    op.add_column(
        "patients",
        sa.Column(
            "phone_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "patients",
        sa.Column("phone_verified_at", sa.DateTime(timezone=True), nullable=True),
    )

    # 5. PostgreSQL owner-level TRUNCATE audit trigger & least-privilege grants
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                """
                CREATE OR REPLACE FUNCTION prevent_audit_logs_truncate()
                RETURNS TRIGGER
                LANGUAGE plpgsql
                AS $$
                BEGIN
                    RAISE EXCEPTION
                        'Audit logs are immutable; TRUNCATE operations are prohibited.'
                        USING ERRCODE = '42501';
                    RETURN NULL;
                END;
                $$;
                """
            )
        )
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_logs_no_truncate ON audit_logs;"))
        op.execute(
            sa.text(
                """
                CREATE TRIGGER trg_audit_logs_no_truncate
                BEFORE TRUNCATE ON audit_logs
                FOR EACH STATEMENT
                EXECUTE FUNCTION prevent_audit_logs_truncate();
                """
            )
        )
        op.execute(
            sa.text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'labsense_app') THEN
                        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
                            test_parameter_org_overrides
                        TO labsense_app;
                        REVOKE ALL ON TABLE audit_logs FROM PUBLIC, labsense_app;
                        GRANT SELECT, INSERT ON TABLE audit_logs TO labsense_app;
                    END IF;
                END
                $$;
                """
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_logs_no_truncate ON audit_logs;"))
        op.execute(sa.text("DROP FUNCTION IF EXISTS prevent_audit_logs_truncate();"))
        op.execute(
            sa.text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'labsense_app') THEN
                        REVOKE ALL ON TABLE test_parameter_org_overrides FROM labsense_app;
                    END IF;
                END
                $$;
                """
            )
        )

    op.drop_column("patients", "phone_verified_at")
    op.drop_column("patients", "phone_verified")

    op.drop_column("users", "mfa_pending_expires_at")
    op.drop_column("users", "mfa_pending_attempts")

    op.drop_index("uq_test_param_org_override_org_param", table_name="test_parameter_org_overrides")
    op.drop_index(
        "ix_test_parameter_org_overrides_parameter_id",
        table_name="test_parameter_org_overrides",
    )
    op.drop_index(
        "ix_test_parameter_org_overrides_organization_id",
        table_name="test_parameter_org_overrides",
    )
    op.drop_table("test_parameter_org_overrides")

    op.execute(sa.text("DELETE FROM test_parameter_aliases WHERE organization_id IS NOT NULL"))
    op.drop_index("uq_test_param_alias_org_norm", table_name="test_parameter_aliases")
    op.drop_index("uq_test_param_alias_global_norm", table_name="test_parameter_aliases")
    op.drop_index("ix_test_parameter_aliases_organization_id", table_name="test_parameter_aliases")
    op.drop_column("test_parameter_aliases", "organization_id")
    op.create_index(
        "uq_test_param_alias_param_norm",
        "test_parameter_aliases",
        ["parameter_id", "normalized_alias"],
        unique=True,
    )

    op.execute(
        sa.text(
            "UPDATE test_results SET parameter_id = NULL "
            "WHERE parameter_id IN "
            "(SELECT id FROM test_parameters WHERE organization_id IS NOT NULL)"
        )
    )
    op.execute(
        sa.text(
            "UPDATE extracted_lab_candidates SET mapped_parameter_id = NULL "
            "WHERE mapped_parameter_id IN "
            "(SELECT id FROM test_parameters WHERE organization_id IS NOT NULL)"
        )
    )
    op.execute(
        sa.text(
            "UPDATE extracted_lab_candidates SET suggested_parameter_id = NULL "
            "WHERE suggested_parameter_id IN "
            "(SELECT id FROM test_parameters WHERE organization_id IS NOT NULL)"
        )
    )
    op.execute(
        sa.text(
            "UPDATE inbound_fhir_quarantine_items SET mapped_parameter_id = NULL "
            "WHERE mapped_parameter_id IN "
            "(SELECT id FROM test_parameters WHERE organization_id IS NOT NULL)"
        )
    )
    op.execute(
        sa.text(
            "DELETE FROM lab_reference_intervals WHERE parameter_id IN "
            "(SELECT id FROM test_parameters WHERE organization_id IS NOT NULL)"
        )
    )
    op.execute(sa.text("DELETE FROM test_parameters WHERE organization_id IS NOT NULL"))

    op.drop_index("uq_test_parameters_org_code", table_name="test_parameters")
    op.drop_index("uq_test_parameters_global_code", table_name="test_parameters")
    op.drop_index("ix_test_parameters_code", table_name="test_parameters")
    op.drop_index("ix_test_parameters_organization_id", table_name="test_parameters")
    op.drop_column("test_parameters", "version")
    op.drop_column("test_parameters", "organization_id")
    op.create_index("ix_test_parameters_code", "test_parameters", ["code"], unique=True)

    op.drop_index("ix_generated_reports_retention_purge", table_name="generated_reports")
    op.drop_column("generated_reports", "storage_purge_last_error")
    op.drop_column("generated_reports", "storage_purge_attempts")
    op.drop_column("generated_reports", "storage_purge_status")
    op.drop_column("generated_reports", "legal_hold_set_by_user_id")
    op.drop_column("generated_reports", "legal_hold_reason")
    op.drop_column("generated_reports", "legal_hold")
    op.drop_column("generated_reports", "purged_at")
    op.drop_column("generated_reports", "retention_expires_at")
