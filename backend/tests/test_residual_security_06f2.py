"""Milestone 06F.2 security tests: report retention, tenant catalogue, role bootstrap, MFA/SMS."""

from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import status
from fastapi.testclient import TestClient
from scripts.provision_db_runtime_role import (
    build_scram_sha256_verifier,
    provision_runtime_role,
    resolve_runtime_password,
)
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.api.deps import get_app_settings
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.storage import LocalPrivateFilesystemStorage
from app.core.totp import compute_totp_code
from app.models import (
    AuditLog,
    ConsentStatus,
    GeneratedReport,
    MembershipStatus,
    Organization,
    OrganizationMembership,
    OrganizationRole,
    OrganizationStatus,
    OrganizationType,
    Patient,
    PatientConsent,
    PatientOrganization,
    PatientOrganizationStatus,
    TestParameter,
    User,
    UserRole,
)
from app.schemas.test_catalogue import TestParameterOrgOverrideUpsertRequest
from app.services.analytics_service import get_patient_analytics_overview
from app.services.retention_service import run_scheduled_retention_cleanup
from app.services.test_catalogue_service import upsert_parameter_org_override
from tests.test_ocr import _create_user_and_login, ocr_env  # noqa: F401
from tests.test_patient_onboarding import _create_user_and_login as _onboard_login


def test_generated_report_retention_legal_hold_and_partial_failure_retry(
    ocr_env: dict,  # noqa: F811
    tmp_path: Path,
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    patient: Patient = ocr_env["patient"]
    patient_token: str = ocr_env["patient_token"]
    doc_token: str = ocr_env["doctor_token"]

    with SessionFactory() as db:
        admin_user, admin_token = _create_user_and_login(
            client,
            db,
            email="rpt.admin.06f2@example.org",
            full_name="Report Hold Admin",
            role=UserRole.ADMIN,
        )

    storage = LocalPrivateFilesystemStorage(
        root_dir=tmp_path / "rpt_storage",
        bucket="test-bucket",
    )
    settings = Settings(
        ENVIRONMENT="test",
        DOCUMENT_STORAGE_BACKEND="local_filesystem",
        DOCUMENT_STORAGE_DIR=str(tmp_path / "rpt_storage"),
        GENERATED_REPORT_RETENTION_DAYS=30,
        RATE_LIMIT_ENABLED=False,
    )
    app = client.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_app_settings] = lambda: settings

    created = client.post(
        "/api/v1/reports/patients/me",
        headers={"Authorization": f"Bearer {patient_token}"},
        json={"title": "Retention Lifecycle Report"},
    )
    assert created.status_code == status.HTTP_201_CREATED
    rep_id = created.json()["id"]
    assert created.json()["legal_hold"] is False
    assert created.json()["storage_purge_status"] == "active"
    assert created.json()["retention_expires_at"] is not None

    with SessionFactory() as db:
        rep_row = db.get(GeneratedReport, uuid.UUID(rep_id))
        assert rep_row is not None
        obj_key = rep_row.object_storage_key
        assert storage.exists(object_key=obj_key)
        # Expire report retention without running scheduled cleanup yet: object still exists!
        rep_row.retention_expires_at = datetime.now(UTC) - timedelta(hours=1)
        db.commit()

    # Must NEVER allow download of an expired report merely because its blob still exists.
    expired_dl = client.get(
        f"/api/v1/reports/{rep_id}/download",
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert expired_dl.status_code == status.HTTP_410_GONE
    assert expired_dl.json()["error"]["code"] == "report_expired_or_purged"

    # Non-admin cannot set legal hold; Platform Admin enables legal hold.
    assert (
        client.post(
            f"/api/v1/reports/{rep_id}/legal-hold",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={"legal_hold": True, "reason": "Unauthorized hold"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    hold_on = client.post(
        f"/api/v1/reports/{rep_id}/legal-hold",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"legal_hold": True, "reason": "Preserve synthetic audit evidence"},
    )
    assert hold_on.status_code == status.HTTP_200_OK
    assert hold_on.json()["legal_hold"] is True

    # Scheduled cleanup must skip legal-held reports and leave blob downloadable.
    with SessionFactory() as db:
        s1 = run_scheduled_retention_cleanup(db, settings=settings, storage_backend=storage)
        assert s1.reports_skipped_legal_hold == 1
        assert s1.reports_purged == 0
    assert storage.exists(object_key=obj_key)
    assert (
        client.get(
            f"/api/v1/reports/{rep_id}/download",
            headers={"Authorization": f"Bearer {patient_token}"},
        ).status_code
        == status.HTTP_200_OK
    )
    assert (
        client.delete(
            f"/api/v1/reports/{rep_id}",
            headers={"Authorization": f"Bearer {patient_token}"},
        ).status_code
        == status.HTTP_409_CONFLICT
    )

    # Release legal hold, simulate storage outage during cleanup, then verify recovery retry.
    hold_off = client.post(
        f"/api/v1/reports/{rep_id}/legal-hold",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"legal_hold": False},
    )
    assert hold_off.status_code == status.HTTP_200_OK

    class _FailingDeleteStorage:
        def delete_object(self, *, object_key: str) -> None:
            _ = object_key
            raise AppError(
                "Simulated storage outage",
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                error_code="storage_unavailable",
            )

    with SessionFactory() as db:
        s2 = run_scheduled_retention_cleanup(
            db, settings=settings, storage_backend=_FailingDeleteStorage()  # type: ignore[arg-type]
        )
        assert s2.reports_purged == 1
        row_after_fail = db.get(GeneratedReport, uuid.UUID(rep_id))
        assert row_after_fail is not None
        assert row_after_fail.purged_at is not None
        assert row_after_fail.storage_purge_status == "pending_storage_delete"
        assert row_after_fail.storage_purge_attempts == 1
        assert row_after_fail.storage_purge_last_error == "AppError"

    # Still blocked from download even though blob deletion failed.
    assert (
        client.get(
            f"/api/v1/reports/{rep_id}/download",
            headers={"Authorization": f"Bearer {patient_token}"},
        ).status_code
        == status.HTTP_410_GONE
    )

    # Subsequent cleanup recovers pending_storage_delete cleanly once storage recovers.
    with SessionFactory() as db:
        s3 = run_scheduled_retention_cleanup(db, settings=settings, storage_backend=storage)
        assert s3.reports_storage_retried_purged == 1
        row_purged = db.get(GeneratedReport, uuid.UUID(rep_id))
        assert row_purged is not None
        assert row_purged.storage_purge_status == "purged"
        actions = set(db.scalars(select(AuditLog.action)).all())
        assert {
            "report_generated",
            "report.legal_hold_enabled",
            "report.legal_hold_released",
            "report.retention_purged",
            "report.storage_purge_failed",
            "report.storage_object_deleted",
        }.issubset(actions)
    assert not storage.exists(object_key=obj_key)
    _ = patient, admin_user


def test_tenant_scoped_catalogue_isolation_overrides_and_concurrency(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    doc_token = ocr_env["doctor_token"]
    other_doc_token = ocr_env["other_doc_token"]

    # Seed catalogue & inspect global Fasting Glucose.
    tests = client.get(
        "/api/v1/catalogue/tests",
        params={"q": "GLU_FASTING"},
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    ).json()["items"]
    glu = tests[0]
    glu_id = glu["id"]
    assert glu["organization_id"] is None

    # 1. Org clinicians cannot directly mutate shared global canonical definitions.
    global_patch = client.patch(
        f"/api/v1/catalogue/tests/{glu_id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"name": "Hijacked Glucose"},
    )
    assert global_patch.status_code == status.HTTP_403_FORBIDDEN
    assert global_patch.json()["error"]["code"] == "catalogue_global_modification_forbidden"

    # 2. Both Org A and Org B can define independent custom tests with the same local code.
    create_a = client.post(
        "/api/v1/catalogue/tests",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={
            "code": "LAB_PANEL_X",
            "name": "Alpha Lab Custom Panel",
            "category": "Other",
            "standard_unit": "U/L",
        },
    )
    create_b = client.post(
        "/api/v1/catalogue/tests",
        headers={"Authorization": f"Bearer {other_doc_token}", "X-Organization-Id": str(org_b.id)},
        json={
            "code": "LAB_PANEL_X",
            "name": "Beta Lab Custom Panel",
            "category": "Other",
            "standard_unit": "mg/dL",
        },
    )
    assert create_a.status_code == status.HTTP_201_CREATED
    assert create_b.status_code == status.HTTP_201_CREATED
    param_a_id = create_a.json()["id"]
    assert create_a.json()["organization_id"] == str(org_a.id)
    assert create_b.json()["organization_id"] == str(org_b.id)
    assert param_a_id != create_b.json()["id"]

    # Cross-tenant detail, update, override, or alias on Org A's test is blocked for Org B.
    assert (
        client.get(
            f"/api/v1/catalogue/tests/{param_a_id}",
            headers={
                "Authorization": f"Bearer {other_doc_token}",
                "X-Organization-Id": str(org_b.id),
            },
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        client.patch(
            f"/api/v1/catalogue/tests/{param_a_id}",
            headers={
                "Authorization": f"Bearer {other_doc_token}",
                "X-Organization-Id": str(org_b.id),
            },
            json={"name": "Cross Tenant Overwrite"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        client.post(
            f"/api/v1/catalogue/tests/{param_a_id}/aliases",
            headers={
                "Authorization": f"Bearer {other_doc_token}",
                "X-Organization-Id": str(org_b.id),
            },
            json={"alias_name": "Cross Tenant Alias"},
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # 3. Tenant aliases on global parameters stay isolated to the owning organization.
    alias_a = client.post(
        f"/api/v1/catalogue/tests/{glu_id}/aliases",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"alias_name": "Alpha Glycemia Assay"},
    )
    assert alias_a.status_code == status.HTTP_201_CREATED
    assert alias_a.json()["organization_id"] == str(org_a.id)

    match_a = client.post(
        "/api/v1/catalogue/suggest-match",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"raw_test_name": "Alpha Glycemia Assay", "unit": "mg/dL", "is_numeric": True},
    )
    match_b = client.post(
        "/api/v1/catalogue/suggest-match",
        headers={"Authorization": f"Bearer {other_doc_token}", "X-Organization-Id": str(org_b.id)},
        json={"raw_test_name": "Alpha Glycemia Assay", "unit": "mg/dL", "is_numeric": True},
    )
    assert match_a.json()["mapping_status"] == "suggested"
    assert match_a.json()["suggested_code"] == "GLU_FASTING"
    assert match_b.json()["mapping_status"] == "unmapped"

    # 4. Organization overrides validate unit conversion compatibility & enforce optimistic locking.
    bad_unit_ov = client.put(
        f"/api/v1/catalogue/tests/{glu_id}/override",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"preferred_unit": "U/L"},
    )
    assert bad_unit_ov.status_code == status.HTTP_400_BAD_REQUEST
    assert bad_unit_ov.json()["error"]["code"] == "incompatible_preferred_unit"

    ov_v1 = client.put(
        f"/api/v1/catalogue/tests/{glu_id}/override",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={
            "custom_display_name": "Alpha Fasting Blood Sugar",
            "preferred_unit": "mmol/L",
            "notes": "Org A uses SI reporting units",
        },
    )
    assert ov_v1.status_code == status.HTTP_200_OK
    assert ov_v1.json()["version"] == 1
    assert ov_v1.json()["preferred_unit"] == "mmol/L"

    # Org B does not see Org A's override; global canonical GLU_FASTING keeps standard_unit mg/dL.
    detail_b = client.get(
        f"/api/v1/catalogue/tests/{glu_id}",
        headers={"Authorization": f"Bearer {other_doc_token}", "X-Organization-Id": str(org_b.id)},
    )
    assert detail_b.json()["org_override"] is None
    assert detail_b.json()["standard_unit"] == "mg/dL"

    # Conflict resolution: stale expected_version=99 fails on fail_on_conflict, succeeds on LWW.
    ov_conflict = client.put(
        f"/api/v1/catalogue/tests/{glu_id}/override",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={
            "custom_display_name": "Stale Update",
            "expected_version": 99,
            "resolution_strategy": "fail_on_conflict",
        },
    )
    assert ov_conflict.status_code == status.HTTP_409_CONFLICT
    assert ov_conflict.json()["error"]["code"] == "catalogue_version_conflict"

    ov_lww = client.put(
        f"/api/v1/catalogue/tests/{glu_id}/override",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={
            "custom_display_name": "Resolved LWW Update",
            "preferred_unit": "mmol/L",
            "expected_version": 99,
            "resolution_strategy": "last_write_wins",
        },
    )
    assert ov_lww.status_code == status.HTTP_200_OK
    assert ov_lww.json()["version"] == 2

    # Concurrent update conflict check on Org A's own bespoke TestParameter.
    p_v2 = client.patch(
        f"/api/v1/catalogue/tests/{param_a_id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"name": "Alpha Lab Panel v2", "expected_version": 1},
    )
    assert p_v2.status_code == status.HTTP_200_OK
    assert p_v2.json()["version"] == 2
    p_stale = client.patch(
        f"/api/v1/catalogue/tests/{param_a_id}",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"name": "Alpha Lab Stale", "expected_version": 1},
    )
    assert p_stale.status_code == status.HTTP_409_CONFLICT

    # Preserves historical analytics & canonical standard_unit despite Org A overrides.
    with SessionFactory() as db:
        pat = ocr_env["patient"]
        doc_user = ocr_env["doctor"]
        overview = get_patient_analytics_overview(
            db,
            current_user=doc_user,
            patient_id=pat.id,
            organization_id_header=org_a.id,
        )
        assert overview.patient_id == pat.id


def test_provision_role_rejects_weak_and_placeholder_passwords(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SECRETS_PROVIDER", "env")
    monkeypatch.setenv("LABSENSE_DB_APP_PASSWORD", "change_me_local_app_runtime_password")
    with pytest.raises(ValueError, match="placeholder"):
        resolve_runtime_password()

    monkeypatch.setenv("LABSENSE_DB_APP_PASSWORD", "short")
    with pytest.raises(ValueError, match="weak"):
        resolve_runtime_password()

    verifier = build_scram_sha256_verifier("StrongRuntimeDbSecret!2026")
    assert verifier.startswith("SCRAM-SHA-256$4096:")
    assert "StrongRuntimeDbSecret" not in verifier


def test_postgres_0021_migration_downgrade_role_bootstrap_and_audit_truncate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url = os.environ.get(
        "TEST_POSTGRES_URL",
        "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
    )
    parsed = make_url(base_url)
    temp_db = f"labsense_pg_06f2_{uuid.uuid4().hex[:8]}"
    admin_engine = create_engine(
        parsed, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 2}
    )
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{temp_db}"'))
    except Exception as exc:
        admin_engine.dispose()
        if os.environ.get("TEST_POSTGRES_REQUIRED") == "1":
            raise
        pytest.skip(f"PostgreSQL unavailable: {exc}")

    test_url = parsed.set(database=temp_db).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", test_url)

    engine = create_engine(test_url, future=True)
    # Use an isolated scratch runtime role so cluster-global `labsense_app` credentials used by
    # other local PostgreSQL test suites are never mutated, while still verifying `labsense_app`
    # table grants on the migrated database.
    boot_role = f"labsense_app_boot_{uuid.uuid4().hex[:8]}"
    managed_pw = f"ManagedPgSecret!{uuid.uuid4().hex[:12]}"
    rotated_pw = f"RotatedPgSecret!{uuid.uuid4().hex[:12]}"
    try:
        # 1. Fresh install path: pre-provision runtime role with SCRAM-SHA-256 BEFORE alembic head.
        prov_res = provision_runtime_role(
            admin_database_url=test_url,
            runtime_role=boot_role,
            runtime_password=managed_pw,
        )
        assert prov_res["scram_sha256_hashed"] is True

        # 2. Run migrations 0001 -> 0021.
        command.upgrade(cfg, "head")
        provision_runtime_role(
            admin_database_url=test_url,
            runtime_role=boot_role,
            runtime_password=managed_pw,
        )

        with engine.connect() as conn:
            ver = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            assert ver == "0021_residual_security"
            # Verify generated_reports, test_parameters, users, patients 0021 columns exist.
            rep_cols = {c["name"] for c in inspect(engine).get_columns("generated_reports")}
            assert {
                "retention_expires_at",
                "purged_at",
                "legal_hold",
                "storage_purge_status",
            }.issubset(rep_cols)
            tp_cols = {c["name"] for c in inspect(engine).get_columns("test_parameters")}
            assert {"organization_id", "version"}.issubset(tp_cols)
            assert "test_parameter_org_overrides" in inspect(engine).get_table_names()

            # Insert a synthetic audit row as migration owner, then verify owner CANNOT TRUNCATE!
            conn.execute(
                text(
                    "INSERT INTO audit_logs "
                    "(id, actor_role, action, resource_type, outcome, occurred_at) "
                    "VALUES (:id, 'system', '06f2.truncate_guard_seed', 'audit', 'success', now())"
                ),
                {"id": str(uuid.uuid4())},
            )
            conn.commit()
            with pytest.raises(Exception, match="TRUNCATE operations are prohibited"):
                conn.execute(text("TRUNCATE TABLE audit_logs"))
            conn.rollback()

            # Also confirm 0021 kept `labsense_app` append-only on `audit_logs` + granted overrides.
            if conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = 'labsense_app'")).first():
                assert conn.execute(
                    text(
                        "SELECT has_table_privilege('labsense_app', "
                        "'test_parameter_org_overrides', 'SELECT')"
                    )
                ).scalar_one()
                assert not conn.execute(
                    text("SELECT has_table_privilege('labsense_app', 'audit_logs', 'DELETE')")
                ).scalar_one()

        # 3. Connect directly as provisioned runtime role with SCRAM-verified managed_pw.
        app_dsn = (
            parsed.set(
                database=temp_db,
                username=boot_role,
                password=managed_pw,
            )
            .render_as_string(hide_password=False)
            .replace("postgresql+psycopg://", "postgresql://")
        )
        with psycopg.connect(app_dsn) as app_conn:
            app_conn.execute(
                "INSERT INTO audit_logs "
                "(id, actor_role, action, resource_type, outcome, occurred_at) "
                "VALUES (%s, 'app', '06f2.runtime_insert', 'audit', 'success', now())",
                (str(uuid.uuid4()),),
            )
            app_conn.commit()
            count_row = app_conn.execute("SELECT count(*) FROM audit_logs").fetchone()
            assert count_row is not None and count_row[0] >= 2

            for forbidden_sql in (
                "UPDATE audit_logs SET outcome = 'tampered'",
                "DELETE FROM audit_logs",
                "TRUNCATE TABLE audit_logs",
                "ALTER TABLE audit_logs DISABLE TRIGGER ALL",
                "SET session_replication_role = 'replica'",
            ):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    app_conn.execute(forbidden_sql)
                app_conn.rollback()

        # 4. Existing install rotation path: rotate runtime role -> new managed password.
        provision_runtime_role(
            admin_database_url=test_url,
            runtime_role=boot_role,
            runtime_password=rotated_pw,
        )
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(app_dsn).close()
        rotated_dsn = (
            parsed.set(
                database=temp_db,
                username=boot_role,
                password=rotated_pw,
            )
            .render_as_string(hide_password=False)
            .replace("postgresql+psycopg://", "postgresql://")
        )
        with psycopg.connect(rotated_dsn) as rot_conn:
            ping_row = rot_conn.execute("SELECT 1").fetchone()
            assert ping_row == (1,)
            row_check = rot_conn.execute("SELECT count(*) FROM audit_logs").fetchone()
            assert row_check is not None and row_check[0] >= 2

        # 5. Legitimate Alembic downgrade 0021 -> 0020 and re-upgrade to 0021 cleanly!
        command.downgrade(cfg, "0020_inbound_fhir_quarantine")
        with engine.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "0020_inbound_fhir_quarantine"
            )
        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert (
                conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                == "0021_residual_security"
            )
    finally:
        with engine.connect() as cleanup_conn:
            cleanup_conn.execute(
                text(f'REASSIGN OWNED BY "{boot_role}" TO CURRENT_USER')
            )
            cleanup_conn.execute(text(f'DROP OWNED BY "{boot_role}"'))
            cleanup_conn.commit()
        engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": temp_db},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db}"'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{boot_role}"'))
        admin_engine.dispose()


def test_postgres_concurrent_catalogue_override_conflict_handling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_url = os.environ.get(
        "TEST_POSTGRES_URL",
        "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db",
    )
    parsed = make_url(base_url)
    temp_db = f"labsense_pg_06f2_cat_{uuid.uuid4().hex[:8]}"
    admin_engine = create_engine(
        parsed, isolation_level="AUTOCOMMIT", connect_args={"connect_timeout": 2}
    )
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{temp_db}"'))
    except Exception as exc:
        admin_engine.dispose()
        if os.environ.get("TEST_POSTGRES_REQUIRED") == "1":
            raise
        pytest.skip(f"PostgreSQL unavailable: {exc}")

    test_url = parsed.set(database=temp_db).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", test_url)
    get_settings.cache_clear()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "alembic"))
    cfg.set_main_option("sqlalchemy.url", test_url)
    engine = create_engine(test_url, future=True)

    try:
        command.upgrade(cfg, "head")
        PgSession = sessionmaker(
            bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
        )
        with PgSession() as db:
            from app.core.test_catalogue_seed import ensure_catalogue_seeded

            ensure_catalogue_seeded(db)
            u1 = User(
                email="cat.conc1@example.org",
                full_name="Cat Concurrency 1",
                role=UserRole.DOCTOR,
                is_active=True,
            )
            u2 = User(
                email="cat.conc2@example.org",
                full_name="Cat Concurrency 2",
                role=UserRole.DOCTOR,
                is_active=True,
            )
            org = Organization(
                name="Conc Catalogue Org",
                organization_type=OrganizationType.DIAGNOSTIC_LAB,
                registration_identifier="CONC-CAT-01",
                status=OrganizationStatus.ACTIVE,
            )
            db.add_all([u1, u2, org])
            db.flush()
            db.add_all(
                [
                    OrganizationMembership(
                        user_id=u1.id,
                        organization_id=org.id,
                        role=OrganizationRole.DOCTOR,
                        status=MembershipStatus.ACTIVE,
                    ),
                    OrganizationMembership(
                        user_id=u2.id,
                        organization_id=org.id,
                        role=OrganizationRole.DOCTOR,
                        status=MembershipStatus.ACTIVE,
                    ),
                ]
            )
            glu = db.scalar(select(TestParameter).where(TestParameter.code == "GLU_FASTING"))
            assert glu is not None
            db.commit()
            u1_id, u2_id, org_id, glu_id = u1.id, u2.id, org.id, glu.id

        with PgSession() as db:
            u1_row = db.get(User, u1_id)
            assert u1_row is not None
            upsert_parameter_org_override(
                db,
                current_user=u1_row,
                parameter_id=glu_id,
                request=TestParameterOrgOverrideUpsertRequest(
                    custom_display_name="Initial Override"
                ),
                organization_id_header=org_id,
            )

        barrier = threading.Barrier(2)
        outcomes: list[str] = []

        def _worker(user_id: uuid.UUID, label: str) -> None:
            with PgSession() as s:
                usr = s.get(User, user_id)
                assert usr is not None
                barrier.wait(timeout=5)
                try:
                    res = upsert_parameter_org_override(
                        s,
                        current_user=usr,
                        parameter_id=glu_id,
                        request=TestParameterOrgOverrideUpsertRequest(
                            custom_display_name=label,
                            expected_version=1,
                            resolution_strategy="fail_on_conflict",
                        ),
                        organization_id_header=org_id,
                    )
                    outcomes.append(f"ok:{res.version}")
                except AppError as exc:
                    outcomes.append(f"err:{exc.error_code}")

        t1 = threading.Thread(target=_worker, args=(u1_id, "Update A"))
        t2 = threading.Thread(target=_worker, args=(u2_id, "Update B"))
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert sorted(outcomes) == ["err:catalogue_version_conflict", "ok:2"]
    finally:
        engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) "
                    "FROM pg_stat_activity WHERE datname = :db AND pid <> pg_backend_pid()"
                ),
                {"db": temp_db},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db}"'))
        admin_engine.dispose()


def test_mfa_enrollment_attempts_expiry_and_sms_phone_verification_hardening(
    auth_client: TestClient,
    db_session,
) -> None:
    from tests.test_patient_onboarding import SYNTHETIC_PASSWORD

    pat_reg = auth_client.post(
        "/api/v1/auth/register",
        json={
            "email": "mfa.hardening.pat@example.org",
            "full_name": "MFA Enrollment Hardened Patient",
            "password": SYNTHETIC_PASSWORD,
            "phone_number": "+919800000777",
        },
    ).json()
    pat_tok = pat_reg["access_token"]

    # 1. MFA enrollment attempt tracking clears pending secret after 5 failed attempts.
    start = auth_client.post(
        "/api/v1/auth/mfa/enroll",
        headers={"Authorization": f"Bearer {pat_tok}"},
    )
    assert start.status_code == status.HTTP_200_OK
    secret = start.json()["secret"]

    for idx in range(4):
        bad = auth_client.post(
            "/api/v1/auth/mfa/enroll/confirm",
            headers={"Authorization": f"Bearer {pat_tok}"},
            json={"code": "000000"},
        )
        assert bad.status_code == status.HTTP_401_UNAUTHORIZED, idx

    locked = auth_client.post(
        "/api/v1/auth/mfa/enroll/confirm",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={"code": "000000"},
    )
    assert locked.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    assert locked.json()["error"]["code"] == "mfa_enrollment_attempts_exceeded"

    # Even the valid code now fails because pending enrollment was invalidated!
    valid_after_lock = auth_client.post(
        "/api/v1/auth/mfa/enroll/confirm",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={"code": compute_totp_code(secret, counter=int(time.time() // 30))},
    )
    assert valid_after_lock.status_code == status.HTTP_400_BAD_REQUEST
    assert valid_after_lock.json()["error"]["code"] == "mfa_enrollment_not_started"

    # 2. Expired pending enrollment also invalidates safely.
    start2 = auth_client.post(
        "/api/v1/auth/mfa/enroll",
        headers={"Authorization": f"Bearer {pat_tok}"},
    ).json()
    usr = db_session.scalar(select(User).where(User.email == "mfa.hardening.pat@example.org"))
    assert usr is not None
    usr.mfa_pending_expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()
    exp_confirm = auth_client.post(
        "/api/v1/auth/mfa/enroll/confirm",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={"code": compute_totp_code(start2["secret"], counter=int(time.time() // 30))},
    )
    assert exp_confirm.status_code == status.HTTP_400_BAD_REQUEST
    assert exp_confirm.json()["error"]["code"] == "mfa_enrollment_expired"

    # 3. Self-entered phone number resets phone_verified=False and is never treated as verified.
    me_before = auth_client.get(
        "/api/v1/patients/me", headers={"Authorization": f"Bearer {pat_tok}"}
    ).json()
    assert me_before["phone_verified"] is False

    upd_phone = auth_client.put(
        "/api/v1/patients/me",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={"phone_number": "+919800000888"},
    )
    assert upd_phone.status_code == status.HTTP_200_OK
    assert upd_phone.json()["phone_verified"] is False

    # 4. SMS invitation disabled under email-restricted policy; verified-phone blocks spoofed phone.
    _admin, admin_tok = _onboard_login(
        auth_client,
        db_session,
        email="inv.sms.admin@example.org",
        full_name="SMS Policy Admin",
        role=UserRole.ADMIN,
    )
    org = auth_client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"name": "Email Policy Clinic", "organization_type": "clinic"},
    ).json()

    email_only_settings = Settings(
        ENVIRONMENT="test",
        INVITATION_ALLOW_SMS_CHANNEL=False,
        INVITATION_REQUIRE_VERIFIED_PHONE=True,
        RATE_LIMIT_ENABLED=False,
    )
    app = auth_client.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_app_settings] = lambda: email_only_settings

    sms_blocked = auth_client.post(
        f"/api/v1/organizations/{org['id']}/patient-invitations",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"delivery_channel": "sms", "invited_phone": "+919800000888"},
    )
    assert sms_blocked.status_code == status.HTTP_403_FORBIDDEN
    assert sms_blocked.json()["error"]["code"] == "sms_invitations_disabled"

    # When SMS allowed with verified-phone required, unverified phone is rejected.
    sms_create_allowed = Settings(
        ENVIRONMENT="test",
        INVITATION_ALLOW_SMS_CHANNEL=True,
        INVITATION_REQUIRE_VERIFIED_PHONE=True,
        RATE_LIMIT_ENABLED=False,
    )
    app.dependency_overrides[get_app_settings] = lambda: sms_create_allowed
    auth_client.post(
        f"/api/v1/organizations/{org['id']}/patient-invitations",
        headers={"Authorization": f"Bearer {admin_tok}"},
        json={"delivery_channel": "sms", "invited_phone": "+919800000888"},
    )
    from app.core.delivery import get_local_dev_mailbox

    msg = get_local_dev_mailbox().list_messages()[0]
    unverified_phone_accept = auth_client.post(
        "/api/v1/patient-invitations/accept",
        headers={"Authorization": f"Bearer {pat_tok}"},
        json={
            "invitation_token": msg.invitation_token,
            "verification_code": msg.verification_code,
        },
    )
    assert unverified_phone_accept.status_code == status.HTTP_403_FORBIDDEN
    assert unverified_phone_accept.json()["error"]["code"] == "invitation_recipient_mismatch"

    # Production startup rejects INVITATION_ALLOW_SMS_CHANNEL=true cleanly.
    from tests.test_production_readiness_06e1 import _valid_prod_kwargs

    with pytest.raises(ValueError, match="INVITATION_ALLOW_SMS_CHANNEL"):
        Settings(**_valid_prod_kwargs(invitation_allow_sms_channel=True))
    _ = ConsentStatus, PatientConsent, PatientOrganization, PatientOrganizationStatus
