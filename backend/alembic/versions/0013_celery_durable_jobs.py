"""Add Celery task correlation, retry metadata, and operational tracking to OCR jobs."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0013_celery_durable_jobs"
down_revision: str | Sequence[str] | None = "0012_longitudinal_reports"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("document_processing_jobs") as batch_op:
        batch_op.add_column(sa.Column("celery_task_id", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("dispatcher_backend", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("queue_name", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("worker_hostname", sa.String(length=255), nullable=True))
        batch_op.add_column(
            sa.Column("max_retries", sa.Integer(), server_default="3", nullable=False)
        )
        batch_op.add_column(
            sa.Column("last_error_category", sa.String(length=64), nullable=True)
        )
        batch_op.add_column(
            sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("processing_duration_ms", sa.Integer(), nullable=True)
        )
        batch_op.create_index(
            "ix_doc_proc_jobs_celery_task_id",
            ["celery_task_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_doc_proc_jobs_org_status_created",
            ["organization_id", "status", "created_at"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("document_processing_jobs") as batch_op:
        batch_op.drop_index("ix_doc_proc_jobs_org_status_created")
        batch_op.drop_index("ix_doc_proc_jobs_celery_task_id")
        batch_op.drop_column("processing_duration_ms")
        batch_op.drop_column("next_retry_at")
        batch_op.drop_column("last_error_category")
        batch_op.drop_column("max_retries")
        batch_op.drop_column("worker_hostname")
        batch_op.drop_column("queue_name")
        batch_op.drop_column("dispatcher_backend")
        batch_op.drop_column("celery_task_id")
