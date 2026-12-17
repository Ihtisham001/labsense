"""Add MFA, email verification/password reset tokens, retention holds, and DB runtime role."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0017_prod_security_gap_closure"
down_revision: str | Sequence[str] | None = "0016_security_audit_immutability"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "email_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "users",
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "mfa_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "users",
        sa.Column("mfa_secret_encrypted", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("mfa_pending_secret_encrypted", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("mfa_enrolled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("mfa_last_verified_step", sa.BigInteger(), nullable=True),
    )

    op.add_column(
        "medical_documents",
        sa.Column(
            "legal_hold",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "medical_documents",
        sa.Column("legal_hold_reason", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "medical_documents",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_medical_documents_deleted_at",
        "medical_documents",
        ["deleted_at"],
        unique=False,
    )

    op.add_column(
        "document_processing_jobs",
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "mfa_recovery_codes",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_mfa_recovery_codes_user_id",
        "mfa_recovery_codes",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_mfa_recovery_codes_code_hash",
        "mfa_recovery_codes",
        ["code_hash"],
        unique=False,
    )
    op.create_index(
        "ix_mfa_recovery_codes_user_used",
        "mfa_recovery_codes",
        ["user_id", "used_at"],
        unique=False,
    )

    op.create_table(
        "mfa_challenges",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ip_address_hash", sa.String(length=64), nullable=True),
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
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        "ix_mfa_challenges_user_id",
        "mfa_challenges",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_mfa_challenges_token_hash",
        "mfa_challenges",
        ["token_hash"],
        unique=True,
    )
    op.create_index(
        "ix_mfa_challenges_expires_at",
        "mfa_challenges",
        ["expires_at"],
        unique=False,
    )

    op.create_table(
        "account_security_tokens",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        "ix_account_security_tokens_user_id",
        "account_security_tokens",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_account_security_tokens_token_hash",
        "account_security_tokens",
        ["token_hash"],
        unique=True,
    )
    op.create_index(
        "ix_account_security_tokens_expires_at",
        "account_security_tokens",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_account_security_tokens_user_purpose",
        "account_security_tokens",
        ["user_id", "purpose"],
        unique=False,
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Create non-superuser, non-owner runtime role `labsense_app` if not already provisioned.
        op.execute(
            """
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'labsense_app') THEN
                    CREATE ROLE labsense_app
                        NOSUPERUSER
                        NOCREATEDB
                        NOCREATEROLE
                        NOINHERIT
                        LOGIN
                        PASSWORD 'change_me_local_app_runtime_password';
                END IF;
            END
            $$;
            """
        )
        op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC, labsense_app;")
        op.execute("GRANT USAGE ON SCHEMA public TO labsense_app;")
        op.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO labsense_app;"
        )
        op.execute(
            "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO labsense_app;"
        )
        op.execute(
            """
            ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO labsense_app;
            """
        )
        op.execute(
            """
            ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT USAGE, SELECT ON SEQUENCES TO labsense_app;
            """
        )
        # Strictly restrict audit_logs to append-only SELECT + INSERT for runtime role.
        op.execute("REVOKE ALL ON TABLE audit_logs FROM PUBLIC, labsense_app;")
        op.execute("GRANT SELECT, INSERT ON TABLE audit_logs TO labsense_app;")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("REVOKE ALL ON TABLE audit_logs FROM labsense_app;")

    op.drop_index(
        "ix_account_security_tokens_user_purpose",
        table_name="account_security_tokens",
    )
    op.drop_index("ix_account_security_tokens_expires_at", table_name="account_security_tokens")
    op.drop_index("ix_account_security_tokens_token_hash", table_name="account_security_tokens")
    op.drop_index("ix_account_security_tokens_user_id", table_name="account_security_tokens")
    op.drop_table("account_security_tokens")

    op.drop_index("ix_mfa_challenges_expires_at", table_name="mfa_challenges")
    op.drop_index("ix_mfa_challenges_token_hash", table_name="mfa_challenges")
    op.drop_index("ix_mfa_challenges_user_id", table_name="mfa_challenges")
    op.drop_table("mfa_challenges")

    op.drop_index("ix_mfa_recovery_codes_user_used", table_name="mfa_recovery_codes")
    op.drop_index("ix_mfa_recovery_codes_code_hash", table_name="mfa_recovery_codes")
    op.drop_index("ix_mfa_recovery_codes_user_id", table_name="mfa_recovery_codes")
    op.drop_table("mfa_recovery_codes")

    op.drop_column("document_processing_jobs", "purged_at")

    op.drop_index("ix_medical_documents_deleted_at", table_name="medical_documents")
    op.drop_column("medical_documents", "deleted_at")
    op.drop_column("medical_documents", "legal_hold_reason")
    op.drop_column("medical_documents", "legal_hold")

    op.drop_column("users", "mfa_last_verified_step")
    op.drop_column("users", "mfa_enrolled_at")
    op.drop_column("users", "mfa_pending_secret_encrypted")
    op.drop_column("users", "mfa_secret_encrypted")
    op.drop_column("users", "mfa_enabled")
    op.drop_column("users", "password_changed_at")
    op.drop_column("users", "email_verified_at")
    op.drop_column("users", "email_verified")
