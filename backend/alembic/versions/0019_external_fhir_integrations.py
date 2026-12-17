"""Add external_fhir_integrations, smart_oauth_launch_states, and fhir_outbound_transfer_jobs."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0019_external_fhir_integrations"
down_revision: str | Sequence[str] | None = "0018_fhir_interoperability"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "external_fhir_integrations",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("environment_type", sa.String(length=32), nullable=False),
        sa.Column(
            "is_local_sandbox",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("fhir_base_url", sa.String(length=500), nullable=False),
        sa.Column(
            "fhir_version",
            sa.String(length=24),
            nullable=False,
            server_default="4.0.1",
        ),
        sa.Column("auth_method", sa.String(length=32), nullable=False),
        sa.Column("smart_authorize_url", sa.String(length=500), nullable=True),
        sa.Column("smart_token_url", sa.String(length=500), nullable=True),
        sa.Column("smart_issuer", sa.String(length=500), nullable=True),
        sa.Column("smart_jwks_url", sa.String(length=500), nullable=True),
        sa.Column("smart_client_id", sa.String(length=160), nullable=True),
        sa.Column("smart_scopes", sa.String(length=500), nullable=True),
        sa.Column("smart_redirect_uri", sa.String(length=500), nullable=True),
        sa.Column("oidc_audience", sa.String(length=255), nullable=True),
        sa.Column("encrypted_client_secret", sa.Text(), nullable=True),
        sa.Column("encrypted_access_token", sa.Text(), nullable=True),
        sa.Column("encrypted_refresh_token", sa.Text(), nullable=True),
        sa.Column("token_type", sa.String(length=32), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("token_scope", sa.String(length=500), nullable=True),
        sa.Column("token_subject_hash", sa.String(length=64), nullable=True),
        sa.Column("tokens_revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connection_status", sa.String(length=32), nullable=False),
        sa.Column("last_health_check_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_successful_health_check_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_message_safe", sa.String(length=500), nullable=True),
        sa.Column(
            "capability_statement_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=True,
        ),
        sa.Column("capability_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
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
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_external_fhir_integrations_organization_id",
        "external_fhir_integrations",
        ["organization_id"],
    )
    op.create_index(
        "ix_ext_fhir_org_active",
        "external_fhir_integrations",
        ["organization_id", "is_active"],
    )

    op.create_table(
        "smart_oauth_launch_states",
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("initiated_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("state_hash", sa.String(length=64), nullable=False),
        sa.Column("encrypted_pkce_verifier", sa.Text(), nullable=False),
        sa.Column("nonce_hash", sa.String(length=64), nullable=False),
        sa.Column("redirect_uri", sa.String(length=500), nullable=False),
        sa.Column("requested_scope", sa.String(length=500), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(["initiated_by_user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["integration_id"], ["external_fhir_integrations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("state_hash"),
    )
    op.create_index(
        "ix_smart_oauth_launch_states_integration_id",
        "smart_oauth_launch_states",
        ["integration_id"],
    )
    op.create_index(
        "ix_smart_oauth_launch_states_organization_id",
        "smart_oauth_launch_states",
        ["organization_id"],
    )
    op.create_index(
        "ix_smart_oauth_states_expires",
        "smart_oauth_launch_states",
        ["expires_at"],
    )

    op.create_table(
        "fhir_outbound_transfer_jobs",
        sa.Column("transfer_identifier", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key_hash", sa.String(length=64), nullable=True),
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("patient_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by_role", sa.String(length=48), nullable=False),
        sa.Column("purpose", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=48), nullable=False),
        sa.Column("target_resource_id", sa.String(length=128), nullable=True),
        sa.Column("bundle_type", sa.String(length=24), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("celery_task_id", sa.String(length=128), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("remote_status_code", sa.Integer(), nullable=True),
        sa.Column("remote_location", sa.String(length=255), nullable=True),
        sa.Column("last_error_category", sa.String(length=64), nullable=True),
        sa.Column("last_error_message_safe", sa.String(length=500), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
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
        sa.ForeignKeyConstraint(
            ["integration_id"], ["external_fhir_integrations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["patient_id"], ["patients.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_fhir_outbound_transfer_jobs_transfer_identifier",
        "fhir_outbound_transfer_jobs",
        ["transfer_identifier"],
        unique=True,
    )
    op.create_index(
        "ix_fhir_outbound_transfer_jobs_integration_id",
        "fhir_outbound_transfer_jobs",
        ["integration_id"],
    )
    op.create_index(
        "ix_fhir_outbound_transfer_jobs_organization_id",
        "fhir_outbound_transfer_jobs",
        ["organization_id"],
    )
    op.create_index(
        "ix_fhir_outbound_transfer_jobs_patient_id",
        "fhir_outbound_transfer_jobs",
        ["patient_id"],
    )
    op.create_index(
        "ix_fhir_outbound_org_created",
        "fhir_outbound_transfer_jobs",
        ["organization_id", "created_at"],
    )
    op.create_index(
        "uq_fhir_outbound_idempotency",
        "fhir_outbound_transfer_jobs",
        ["integration_id", "idempotency_key_hash"],
        unique=True,
        postgresql_where=sa.text("idempotency_key_hash IS NOT NULL"),
        sqlite_where=sa.text("idempotency_key_hash IS NOT NULL"),
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'labsense_app') THEN
                    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
                        external_fhir_integrations,
                        smart_oauth_launch_states,
                        fhir_outbound_transfer_jobs
                    TO labsense_app;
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
                    REVOKE ALL ON TABLE
                        fhir_outbound_transfer_jobs,
                        smart_oauth_launch_states,
                        external_fhir_integrations
                    FROM labsense_app;
                END IF;
            END
            $$;
            """
        )

    op.drop_index("uq_fhir_outbound_idempotency", table_name="fhir_outbound_transfer_jobs")
    op.drop_index("ix_fhir_outbound_org_created", table_name="fhir_outbound_transfer_jobs")
    op.drop_index(
        "ix_fhir_outbound_transfer_jobs_patient_id",
        table_name="fhir_outbound_transfer_jobs",
    )
    op.drop_index(
        "ix_fhir_outbound_transfer_jobs_organization_id",
        table_name="fhir_outbound_transfer_jobs",
    )
    op.drop_index(
        "ix_fhir_outbound_transfer_jobs_integration_id",
        table_name="fhir_outbound_transfer_jobs",
    )
    op.drop_index(
        "ix_fhir_outbound_transfer_jobs_transfer_identifier",
        table_name="fhir_outbound_transfer_jobs",
    )
    op.drop_table("fhir_outbound_transfer_jobs")

    op.drop_index("ix_smart_oauth_states_expires", table_name="smart_oauth_launch_states")
    op.drop_index(
        "ix_smart_oauth_launch_states_organization_id",
        table_name="smart_oauth_launch_states",
    )
    op.drop_index(
        "ix_smart_oauth_launch_states_integration_id",
        table_name="smart_oauth_launch_states",
    )
    op.drop_table("smart_oauth_launch_states")

    op.drop_index("ix_ext_fhir_org_active", table_name="external_fhir_integrations")
    op.drop_index(
        "ix_external_fhir_integrations_organization_id",
        table_name="external_fhir_integrations",
    )
    op.drop_table("external_fhir_integrations")
