-- LabSense local PostgreSQL initialization script
-- Extensions required for future security/analytics milestones can be enabled here.
-- Database-level audit_logs immutability trigger (`trg_audit_logs_immutable`) is managed via Alembic migration 0016_security_audit_immutability.
CREATE EXTENSION IF NOT EXISTS pgcrypto;
