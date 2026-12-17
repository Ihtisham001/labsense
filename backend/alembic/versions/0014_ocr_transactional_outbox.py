"""Add PostgreSQL transactional outbox table and execution lease column for OCR dispatch."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0014_ocr_transactional_outbox"
down_revision: str | Sequence[str] | None = "0013_celery_durable_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("document_processing_jobs") as batch_op:
        batch_op.add_column(
            sa.Column("execution_lease_expires_at", sa.DateTime(timezone=True), nullable=True)
        )

    op.create_table(
        "ocr_dispatch_outbox_events",
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column(
            "event_type",
            sa.String(length=64),
            server_default="ocr.dispatch_requested",
            nullable=False,
        ),
        sa.Column("destination_queue", sa.String(length=64), nullable=False),
        sa.Column("celery_task_id", sa.String(length=255), nullable=False),
        sa.Column(
            "payload_json",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="5", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_category", sa.String(length=64), nullable=True),
        sa.Column("last_error_safe", sa.String(length=255), nullable=True),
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
            ["job_id"], ["document_processing_jobs.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ocr_outbox_job_id",
        "ocr_dispatch_outbox_events",
        ["job_id"],
        unique=False,
    )
    op.create_index(
        "ix_ocr_outbox_org_id",
        "ocr_dispatch_outbox_events",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_ocr_outbox_celery_task_id",
        "ocr_dispatch_outbox_events",
        ["celery_task_id"],
        unique=False,
    )
    op.create_index(
        "ix_ocr_outbox_status",
        "ocr_dispatch_outbox_events",
        ["status"],
        unique=False,
    )
    op.create_index(
        "ix_ocr_outbox_next_attempt_at",
        "ocr_dispatch_outbox_events",
        ["next_attempt_at"],
        unique=False,
    )
    op.create_index(
        "ix_ocr_outbox_pending_schedule",
        "ocr_dispatch_outbox_events",
        ["status", "next_attempt_at", "created_at"],
        unique=False,
    )
    op.create_index(
        "uq_ocr_outbox_active_job",
        "ocr_dispatch_outbox_events",
        ["job_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'retry_pending')"),
        sqlite_where=sa.text("status IN ('pending', 'retry_pending')"),
    )


def downgrade() -> None:
    op.drop_index("uq_ocr_outbox_active_job", table_name="ocr_dispatch_outbox_events")
    op.drop_index("ix_ocr_outbox_pending_schedule", table_name="ocr_dispatch_outbox_events")
    op.drop_index("ix_ocr_outbox_next_attempt_at", table_name="ocr_dispatch_outbox_events")
    op.drop_index("ix_ocr_outbox_status", table_name="ocr_dispatch_outbox_events")
    op.drop_index("ix_ocr_outbox_celery_task_id", table_name="ocr_dispatch_outbox_events")
    op.drop_index("ix_ocr_outbox_org_id", table_name="ocr_dispatch_outbox_events")
    op.drop_index("ix_ocr_outbox_job_id", table_name="ocr_dispatch_outbox_events")
    op.drop_table("ocr_dispatch_outbox_events")

    with op.batch_alter_table("document_processing_jobs") as batch_op:
        batch_op.drop_column("execution_lease_expires_at")
