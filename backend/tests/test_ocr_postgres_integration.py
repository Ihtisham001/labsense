"""Real PostgreSQL + Alembic concurrency and consent integration tests for Milestone 04A.2."""

import os
import uuid
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.processing_queue import DocumentProcessingDispatcher
from app.core.security import hash_password
from app.core.storage import LocalPrivateFilesystemStorage
from app.models import (
    AuditLog,
    ConsentStatus,
    DocumentCategory,
    DocumentProcessingJob,
    DocumentProcessingStatus,
    DocumentStatus,
    ExtractedLabCandidate,
    LaboratoryReport,
    MedicalDocument,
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
    ProcessingJobStatus,
    TestResult,
    User,
    UserRole,
)
from app.schemas.ocr import CandidateApproveRequest
from app.services.ocr_service import (
    approve_extracted_candidate,
    execute_ocr_processing_job,
    request_document_processing,
)
from tests.test_ocr import _make_text_pdf

DEFAULT_ADMIN_PG_URL = (
    "postgresql+psycopg://labsense_user:change_me_local_dev_password@localhost:5452/labsense_db"
)


class _NoOpDispatcher(DocumentProcessingDispatcher):
    backend_name = "pg_integration_noop"

    def dispatch(
        self,
        *,
        job_id: uuid.UUID,
        worker_fn: Callable[[uuid.UUID], None],
    ) -> Future[None] | None:
        return None


@pytest.fixture()
def pg_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
    """Spin up a clean ephemeral PostgreSQL database migrated through Alembic 0009."""
    base_url = os.environ.get("TEST_POSTGRES_URL", DEFAULT_ADMIN_PG_URL)
    parsed = make_url(base_url)
    temp_db_name = f"labsense_pg_test_{uuid.uuid4().hex[:10]}"
    admin_engine = create_engine(
        parsed,
        isolation_level="AUTOCOMMIT",
        connect_args={"connect_timeout": 2},
    )
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{temp_db_name}"'))
    except Exception as exc:
        admin_engine.dispose()
        if os.environ.get("TEST_POSTGRES_REQUIRED") == "1":
            raise
        pytest.skip(
            f"PostgreSQL integration server unavailable on {parsed.host}:{parsed.port}: {exc}"
        )

    test_url = parsed.set(database=temp_db_name)
    test_url_str = test_url.render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", test_url_str)
    get_settings.cache_clear()
    alembic_cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    alembic_cfg.set_main_option(
        "script_location",
        str(Path(__file__).resolve().parents[1] / "alembic"),
    )
    alembic_cfg.set_main_option("sqlalchemy.url", test_url_str)

    engine = create_engine(test_url, future=True, pool_size=8, max_overflow=8)
    try:
        command.upgrade(alembic_cfg, "head")
        # Verify clean downgrade through 0009/0010 and upgrade back to head (0011) on PostgreSQL.
        command.downgrade(alembic_cfg, "0009_ocr_audit_hardening")
        command.upgrade(alembic_cfg, "head")

        PgSession = sessionmaker(bind=engine, autocommit=False, autoflush=False)
        storage_dir = tmp_path / "pg_private_docs"
        storage = LocalPrivateFilesystemStorage(root_dir=storage_dir, bucket="pg-test-bucket")
        settings = Settings(
            DATABASE_URL=test_url_str,
            DOCUMENT_STORAGE_DIR=str(storage_dir),
            OCR_PROCESSING_BACKEND="local_thread_pool",
        )

        pdf_bytes = _make_text_pdf(
            [
                "Hemoglobin: 13.5 g/dL (13.0-17.0)",
                "WBC Count: 7,500 cells/cumm (4,000-11,000)",
                "Platelet Count: 250,000 /cumm (150,000-450,000)",
                "Total Cholesterol: 218 mg/dL (< 200) HIGH",
            ]
        )

        with PgSession() as db:
            org = Organization(
                name="PostgreSQL Diagnostic Lab",
                organization_type=OrganizationType.DIAGNOSTIC_LAB,
                status=OrganizationStatus.ACTIVE,
            )
            doctor = User(
                email="pg.doctor@example.org",
                full_name="PG Doctor",
                role=UserRole.DOCTOR,
                password_hash=hash_password("StrongTestPass!123"),
                is_active=True,
            )
            lab_staff = User(
                email="pg.lab@example.org",
                full_name="PG Lab Staff",
                role=UserRole.LABORATORY_STAFF,
                password_hash=hash_password("StrongTestPass!123"),
                is_active=True,
            )
            patient_user = User(
                email="pg.patient@example.org",
                full_name="PG Patient",
                role=UserRole.PATIENT,
                password_hash=hash_password("StrongTestPass!123"),
                is_active=True,
            )
            db.add_all([org, doctor, lab_staff, patient_user])
            db.flush()

            db.add_all(
                [
                    OrganizationMembership(
                        user_id=doctor.id,
                        organization_id=org.id,
                        role=OrganizationRole.DOCTOR,
                        status=MembershipStatus.ACTIVE,
                    ),
                    OrganizationMembership(
                        user_id=lab_staff.id,
                        organization_id=org.id,
                        role=OrganizationRole.LABORATORY_STAFF,
                        status=MembershipStatus.ACTIVE,
                    ),
                ]
            )
            patient = Patient(
                user_id=patient_user.id,
                mrn="LS-PG-001",
                full_name="Synthetic PG Patient",
                email="pg.patient@example.org",
                is_synthetic=True,
            )
            db.add(patient)
            db.flush()

            db.add(
                PatientOrganization(
                    patient_id=patient.id,
                    organization_id=org.id,
                    external_patient_reference="PG-EXT-001",
                    status=PatientOrganizationStatus.ACTIVE,
                )
            )
            consent = PatientConsent(
                patient_id=patient.id,
                organization_id=org.id,
                purpose="clinical_review",
                status=ConsentStatus.GRANTED,
                granted_at=datetime.now(UTC) - timedelta(minutes=5),
                expires_at=datetime.now(UTC) + timedelta(days=30),
                recorded_by_user_id=patient_user.id,
                policy_version="v1.0",
            )
            doc_id = uuid.uuid4()
            stored_obj = storage.put_bytes(
                organization_id=org.id,
                patient_id=patient.id,
                document_id=doc_id,
                extension=".pdf",
                data=pdf_bytes,
            )
            doc = MedicalDocument(
                id=doc_id,
                patient_id=patient.id,
                organization_id=org.id,
                uploaded_by_user_id=doctor.id,
                document_category=DocumentCategory.LABORATORY_REPORT,
                description="PG Integration Panel",
                original_filename="pg_panel.pdf",
                mime_type="application/pdf",
                file_size_bytes=stored_obj.size_bytes,
                sha256_checksum=stored_obj.sha256_checksum,
                object_storage_bucket=stored_obj.bucket,
                object_storage_key=stored_obj.object_key,
                storage_provider=stored_obj.storage_provider,
                document_status=DocumentStatus.ACTIVE,
                processing_status=DocumentProcessingStatus.PENDING,
            )
            db.add_all([consent, doc])
            db.commit()

            env = {
                "engine": engine,
                "session_factory": PgSession,
                "settings": settings,
                "storage": storage,
                "org_id": org.id,
                "doctor_id": doctor.id,
                "lab_staff_id": lab_staff.id,
                "patient_id": patient.id,
                "consent_id": consent.id,
                "document_id": doc.id,
            }
        yield env
    finally:
        engine.dispose()
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :dbname AND pid <> pg_backend_pid()"
                ),
                {"dbname": temp_db_name},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db_name}"'))
        admin_engine.dispose()


def test_postgres_migration_0009_and_0010_catalogue_schema(pg_env: dict) -> None:
    insp = inspect(pg_env["engine"])
    job_cols = {c["name"] for c in insp.get_columns("document_processing_jobs")}
    assert "purpose" in job_cols

    lab_indexes = {idx["name"] for idx in insp.get_indexes("laboratory_reports")}
    assert "uq_laboratory_reports_doc_org_code" in lab_indexes
    assert "uq_laboratory_reports_doc_org" not in lab_indexes

    tables = set(insp.get_table_names())
    assert {
        "test_parameter_aliases",
        "lab_units",
        "unit_conversion_rules",
        "lab_reference_intervals",
    }.issubset(tables)

    report_indexes = {idx["name"] for idx in insp.get_indexes("laboratory_reports")}
    result_indexes = {idx["name"] for idx in insp.get_indexes("test_results")}
    assert "ix_lab_reports_patient_org_dates" in report_indexes
    assert "ix_test_results_param_verified_approved" in result_indexes
    assert "ix_test_results_report_param_verified" in result_indexes

    SessionFactory = pg_env["session_factory"]
    from app.models import TestParameter

    with SessionFactory() as db:
        params = db.scalars(select(TestParameter)).all()
        assert len(params) >= 25
        assert all(p.reference_low is None and p.reference_high is None for p in params)


def test_postgres_concurrent_processing_requests_and_approvals(pg_env: dict) -> None:
    SessionFactory = pg_env["session_factory"]
    settings: Settings = pg_env["settings"]
    storage: LocalPrivateFilesystemStorage = pg_env["storage"]
    doc_id: uuid.UUID = pg_env["document_id"]
    doctor_id: uuid.UUID = pg_env["doctor_id"]
    lab_staff_id: uuid.UUID = pg_env["lab_staff_id"]
    noop = _NoOpDispatcher()

    def _queue_attempt(user_id: uuid.UUID) -> tuple[str, uuid.UUID | None]:
        with SessionFactory() as db:
            user = db.get(User, user_id)
            assert user is not None
            try:
                res = request_document_processing(
                    db,
                    settings=settings,
                    current_user=user,
                    document_id=doc_id,
                    dispatcher=noop,
                    session_factory=SessionFactory,
                    storage_backend=storage,
                )
                return ("ok", res.id)
            except AppError as exc:
                return (exc.error_code, None)

    # Concurrent POST /process attempts serialize cleanly: one queues, one hits 409 conflict.
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_queue_attempt, doctor_id)
        f2 = pool.submit(_queue_attempt, lab_staff_id)
        outcomes = [f1.result(), f2.result()]

    statuses = sorted(o[0] for o in outcomes)
    assert statuses == ["ok", "processing_already_in_progress"]
    queued_job_id = [o[1] for o in outcomes if o[0] == "ok"][0]
    assert queued_job_id is not None

    execute_ocr_processing_job(
        queued_job_id,
        settings=settings,
        session_factory=SessionFactory,
        storage_backend=storage,
    )

    with SessionFactory() as db:
        candidates = db.scalars(
            select(ExtractedLabCandidate)
            .where(ExtractedLabCandidate.document_id == doc_id)
            .order_by(ExtractedLabCandidate.created_at.asc())
        ).all()
        assert len(candidates) == 4
        by_name = {c.test_name_original: c.id for c in candidates}

    def _approve_attempt(
        user_id: uuid.UUID,
        cand_id: uuid.UUID,
        req: CandidateApproveRequest | None = None,
    ) -> tuple[str, uuid.UUID | None]:
        with SessionFactory() as db:
            user = db.get(User, user_id)
            assert user is not None
            try:
                res = approve_extracted_candidate(
                    db,
                    current_user=user,
                    candidate_id=cand_id,
                    request=req,
                )
                return ("ok", res.confirmed_result.report_id)
            except AppError as exc:
                return (exc.error_code, None)

    # 1. Concurrent same-candidate approval race in PostgreSQL -> strictly one ok, one 409.
    with ThreadPoolExecutor(max_workers=2) as pool:
        a1 = pool.submit(_approve_attempt, doctor_id, by_name["Hemoglobin"])
        a2 = pool.submit(_approve_attempt, lab_staff_id, by_name["Hemoglobin"])
        race_results = sorted([a1.result()[0], a2.result()[0]])
    assert race_results == ["candidate_already_approved", "ok"]

    # 2. Concurrent approvals of DIFFERENT candidates share ONE default LaboratoryReport safely.
    with ThreadPoolExecutor(max_workers=2) as pool:
        b1 = pool.submit(_approve_attempt, doctor_id, by_name["WBC Count"])
        b2 = pool.submit(_approve_attempt, lab_staff_id, by_name["Platelet Count"])
        b1_res, b2_res = b1.result(), b2.result()
    assert b1_res[0] == "ok" and b2_res[0] == "ok"
    assert b1_res[1] == b2_res[1]

    # 3. Distinct report_code creates a second LaboratoryReport for the same document cleanly.
    lipid_status, lipid_report_id = _approve_attempt(
        doctor_id,
        by_name["Total Cholesterol"],
        CandidateApproveRequest(report_code="LIPID-PG-01", lab_name="PG Lipid Unit"),
    )
    assert lipid_status == "ok"
    assert lipid_report_id is not None and lipid_report_id != b1_res[1]

    with SessionFactory() as db:
        reports = db.scalars(
            select(LaboratoryReport).where(LaboratoryReport.document_id == doc_id)
        ).all()
        assert len(reports) == 2
        confirmed = db.scalars(select(TestResult)).all()
        assert len(confirmed) == 4


def test_postgres_worker_revoked_consent_fails_closed(pg_env: dict) -> None:
    SessionFactory = pg_env["session_factory"]
    settings: Settings = pg_env["settings"]
    storage: LocalPrivateFilesystemStorage = pg_env["storage"]
    doc_id: uuid.UUID = pg_env["document_id"]
    doctor_id: uuid.UUID = pg_env["doctor_id"]
    consent_id: uuid.UUID = pg_env["consent_id"]

    with SessionFactory() as db:
        doctor = db.get(User, doctor_id)
        assert doctor is not None
        queued = request_document_processing(
            db,
            settings=settings,
            current_user=doctor,
            document_id=doc_id,
            dispatcher=_NoOpDispatcher(),
            session_factory=SessionFactory,
            storage_backend=storage,
        )

    # Revoke consent in PostgreSQL before worker executes the queued job.
    with SessionFactory() as db:
        consent = db.get(PatientConsent, consent_id)
        assert consent is not None
        consent.status = ConsentStatus.REVOKED
        consent.revoked_at = datetime.now(UTC)
        consent.revocation_reason = "PG consent revocation test"
        db.commit()

    execute_ocr_processing_job(
        queued.id,
        settings=settings,
        session_factory=SessionFactory,
        storage_backend=storage,
    )

    with SessionFactory() as db:
        job = db.get(DocumentProcessingJob, queued.id)
        assert job is not None
        assert job.status == ProcessingJobStatus.FAILED
        assert job.error_code == "consent_or_access_revoked"
        assert job.extracted_text is None
        assert job.extracted_pages_json is None

        candidates = db.scalars(
            select(ExtractedLabCandidate).where(ExtractedLabCandidate.document_id == doc_id)
        ).all()
        assert candidates == []

        audit_actions = set(
            db.scalars(select(AuditLog.action).where(AuditLog.resource_id == str(queued.id))).all()
        )
        assert {"ocr_access_denied", "ocr_processing_failed"}.issubset(audit_actions)


def test_postgres_longitudinal_analytics_queries_pagination_and_indexes(pg_env: dict) -> None:
    """Verify PostgreSQL SQL date/pagination pushdown and O(1) query behavior at scale."""
    from decimal import Decimal

    from sqlalchemy import event

    from app.core.test_catalogue_seed import ensure_catalogue_seeded
    from app.models import ReportValidationStatus, TestParameter
    from app.services.analytics_service import (
        get_patient_analytics_overview,
        list_patient_historical_results,
    )

    SessionFactory = pg_env["session_factory"]
    org_id: uuid.UUID = pg_env["org_id"]
    doctor_id: uuid.UUID = pg_env["doctor_id"]
    patient_id: uuid.UUID = pg_env["patient_id"]

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        glu = db.scalar(select(TestParameter).where(TestParameter.code == "GLU_FASTING"))
        hgb = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        assert glu and hgb

        # Seed 30 reports x 2 analytes = 60 verified measurements + 1 rejected report.
        base_dt = datetime(2025, 1, 1, 9, 0, tzinfo=UTC)
        for idx in range(30):
            rpt = LaboratoryReport(
                patient_id=patient_id,
                organization_id=org_id,
                lab_name="PG Scale Lab",
                report_code=f"PG-SCALE-{idx:03d}",
                collected_at=base_dt + timedelta(days=idx * 10),
                validation_status=ReportValidationStatus.VALIDATED,
            )
            db.add(rpt)
            db.flush()
            use_mmol = idx % 2 == 0
            db.add_all(
                [
                    TestResult(
                        report_id=rpt.id,
                        parameter_id=glu.id,
                        raw_parameter_name="Fasting Glucose",
                        numeric_value=Decimal("5.2") if use_mmol else Decimal("96"),
                        unit="mmol/L" if use_mmol else "mg/dL",
                        original_value_text="5.2" if use_mmol else "96",
                        original_numeric_value=Decimal("5.2") if use_mmol else Decimal("96"),
                        original_unit="mmol/L" if use_mmol else "mg/dL",
                        is_verified=True,
                        approved_at=base_dt + timedelta(days=idx * 10),
                    ),
                    TestResult(
                        report_id=rpt.id,
                        parameter_id=hgb.id,
                        raw_parameter_name="Hemoglobin",
                        numeric_value=Decimal("13.5"),
                        unit="g/dL",
                        original_value_text="13.5",
                        original_numeric_value=Decimal("13.5"),
                        original_unit="g/dL",
                        is_verified=True,
                        approved_at=base_dt + timedelta(days=idx * 10),
                    ),
                ]
            )
        # Extra unverified row & rejected report that MUST stay excluded.
        rej_rpt = LaboratoryReport(
            patient_id=patient_id,
            organization_id=org_id,
            lab_name="PG Scale Lab",
            report_code="PG-REJECTED-ROW",
            collected_at=base_dt + timedelta(days=500),
            validation_status=ReportValidationStatus.REJECTED,
        )
        db.add(rej_rpt)
        db.flush()
        db.add(
            TestResult(
                report_id=rej_rpt.id,
                parameter_id=hgb.id,
                raw_parameter_name="Hemoglobin",
                numeric_value=Decimal("22.0"),
                unit="g/dL",
                is_verified=True,
            )
        )
        db.commit()

    # Track SQL statement count executed during overview + paginated queries.
    sql_count = 0

    def _count_sql(*_args, **_kwargs) -> None:
        nonlocal sql_count
        sql_count += 1

    event.listen(pg_env["engine"], "before_cursor_execute", _count_sql)
    try:
        with SessionFactory() as db:
            doctor = db.get(User, doctor_id)
            assert doctor is not None

            sql_count = 0
            overview = get_patient_analytics_overview(
                db,
                current_user=doctor,
                patient_id=patient_id,
                organization_id_header=org_id,
            )
            overview_queries = sql_count

            assert overview.total_verified_results == 60
            assert overview.canonical_biomarker_count == 2
            # Batched conversion + interval lookup eliminates N+1 across 60 mixed-unit points!
            assert overview_queries <= 25

            sql_count = 0
            page = list_patient_historical_results(
                db,
                current_user=doctor,
                patient_id=patient_id,
                organization_id_header=org_id,
                start_date=(base_dt + timedelta(days=100)).date(),
                end_date=(base_dt + timedelta(days=200)).date(),
                offset=5,
                limit=10,
            )
            page_queries = sql_count
            assert page.total == 22  # 11 reports x 2 analytes in [100, 200] days inclusive
            assert len(page.items) == 10
            assert page_queries <= 25
    finally:
        event.remove(pg_env["engine"], "before_cursor_execute", _count_sql)


def test_postgres_longitudinal_report_migration_0012_generation_and_revocation(
    pg_env: dict,
) -> None:
    """Verify migration 0012 schema, real PDF persistence, download, and PG revocation."""
    from decimal import Decimal

    import pymupdf

    from app.core.exceptions import AppError
    from app.core.test_catalogue_seed import ensure_catalogue_seeded
    from app.models import GeneratedReport, ReportValidationStatus, TestParameter
    from app.schemas.report import GenerateLongitudinalReportRequest
    from app.services.report_service import (
        generate_longitudinal_report,
        prepare_generated_report_download,
    )

    insp = inspect(pg_env["engine"])
    assert "generated_reports" in set(insp.get_table_names())
    rpt_indexes = {idx["name"] for idx in insp.get_indexes("generated_reports")}
    assert {
        "ix_generated_reports_patient_gen",
        "ix_generated_reports_org_patient_gen",
    }.issubset(rpt_indexes)

    SessionFactory = pg_env["session_factory"]
    settings: Settings = pg_env["settings"]
    storage: LocalPrivateFilesystemStorage = pg_env["storage"]
    org_id: uuid.UUID = pg_env["org_id"]
    doctor_id: uuid.UUID = pg_env["doctor_id"]
    patient_id: uuid.UUID = pg_env["patient_id"]
    consent_id: uuid.UUID = pg_env["consent_id"]

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        glu = db.scalar(select(TestParameter).where(TestParameter.code == "GLU_FASTING"))
        assert glu is not None
        rpt = LaboratoryReport(
            patient_id=patient_id,
            organization_id=org_id,
            lab_name="PG Clinical Diagnostic Center",
            report_code="PG-RPT-100",
            collected_at=datetime(2026, 4, 15, 9, 0, tzinfo=UTC),
            validation_status=ReportValidationStatus.VALIDATED,
        )
        db.add(rpt)
        db.flush()
        db.add(
            TestResult(
                report_id=rpt.id,
                parameter_id=glu.id,
                raw_parameter_name="Fasting Blood Glucose",
                numeric_value=Decimal("5.5"),
                unit="mmol/L",
                original_value_text="5.5",
                original_numeric_value=Decimal("5.5"),
                original_unit="mmol/L",
                is_verified=True,
                approved_at=datetime(2026, 4, 15, 10, 0, tzinfo=UTC),
            )
        )
        db.commit()

        doctor = db.get(User, doctor_id)
        assert doctor is not None
        created = generate_longitudinal_report(
            db,
            settings=settings,
            current_user=doctor,
            patient_id=patient_id,
            request=GenerateLongitudinalReportRequest(title="PG Report Verification"),
            organization_id_header=org_id,
            storage_backend=storage,
        )
        assert created.measurement_count == 1
        assert created.file_size_bytes > 500

        dl_row, stream = prepare_generated_report_download(
            db,
            settings=settings,
            current_user=doctor,
            report_id=created.id,
            organization_id_header=org_id,
            storage_backend=storage,
        )
        pdf_bytes = b"".join(stream)
        assert dl_row.id == created.id
        parsed = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        full_text = "\n".join(pg.get_text() for pg in parsed)
        assert "PG Report Verification" in full_text
        assert "5.5 mmol/L" in full_text

        # Revoke consent in PostgreSQL -> download must immediately fail closed!
        consent_row = db.get(PatientConsent, consent_id)
        assert consent_row is not None
        consent_row.status = ConsentStatus.REVOKED
        consent_row.revoked_at = datetime.now(UTC)
        db.commit()

        try:
            prepare_generated_report_download(
                db,
                settings=settings,
                current_user=doctor,
                report_id=created.id,
                organization_id_header=org_id,
                storage_backend=storage,
            )
            raise AssertionError("Expected consent_required on revoked PG consent download")
        except AppError as exc:
            assert exc.error_code == "consent_required"

        persisted = db.get(GeneratedReport, created.id)
        assert persisted is not None
        audit_actions = set(db.scalars(select(AuditLog.action)).all())
        assert {
            "report_generated",
            "report_downloaded",
            "report_access_denied",
        }.issubset(audit_actions)


def test_postgres_celery_0013_schema_and_durable_recovery(pg_env: dict) -> None:
    """Verify migration 0013 columns/indexes, Celery job persistence, and stalled recovery on PG."""
    from app.services.ocr_service import (
        get_ocr_operations_summary,
        recover_stalled_ocr_jobs,
        retry_failed_ocr_job,
    )

    insp = inspect(pg_env["engine"])
    job_cols = {col["name"] for col in insp.get_columns("document_processing_jobs")}
    assert {
        "celery_task_id",
        "dispatcher_backend",
        "queue_name",
        "worker_hostname",
        "max_retries",
        "last_error_category",
        "next_retry_at",
        "processing_duration_ms",
    }.issubset(job_cols)

    job_indexes = {idx["name"] for idx in insp.get_indexes("document_processing_jobs")}
    assert {
        "ix_doc_proc_jobs_celery_task_id",
        "ix_doc_proc_jobs_org_status_created",
    }.issubset(job_indexes)

    SessionFactory = pg_env["session_factory"]
    settings: Settings = pg_env["settings"]
    storage: LocalPrivateFilesystemStorage = pg_env["storage"]
    org_id: uuid.UUID = pg_env["org_id"]
    doctor_id: uuid.UUID = pg_env["doctor_id"]
    doc_id: uuid.UUID = pg_env["document_id"]
    patient_id: uuid.UUID = pg_env["patient_id"]

    with SessionFactory() as db:
        stalled_job = DocumentProcessingJob(
            document_id=doc_id,
            organization_id=org_id,
            patient_id=patient_id,
            requested_by_user_id=doctor_id,
            purpose="clinical_review",
            status=ProcessingJobStatus.QUEUED,
            processing_stage="queued",
            dispatcher_backend="celery_redis",
            queue_name="ocr_processing",
            celery_task_id=f"pg-stalled-{uuid.uuid4()}",
            max_retries=3,
            created_at=datetime.now(UTC) - timedelta(minutes=30),
        )
        db.add(stalled_job)
        db.commit()
        stalled_id = stalled_job.id

        doctor = db.get(User, doctor_id)
        assert doctor is not None

        ops_before = get_ocr_operations_summary(
            db, settings=settings, current_user=doctor, organization_id=org_id
        )
        assert ops_before.queued_count == 1
        assert ops_before.stalled_count == 1

        rec = recover_stalled_ocr_jobs(
            db,
            settings=settings,
            current_user=doctor,
            organization_id=org_id,
            stalled_after_seconds=60,
            requeue=False,
        )
        assert rec.recovered_job_ids == [stalled_id]

        # Manual retry preserves historical failed row & dispatches a new job cleanly.
        retried = retry_failed_ocr_job(
            db,
            settings=settings,
            current_user=doctor,
            job_id=stalled_id,
            organization_id_header=org_id,
            dispatcher=_NoOpDispatcher(),
            storage_backend=storage,
        )
        assert retried.id != stalled_id
        assert retried.celery_task_id is not None

        all_jobs = list(
            db.scalars(
                select(DocumentProcessingJob).where(
                    DocumentProcessingJob.document_id == doc_id
                )
            ).all()
        )
        assert len(all_jobs) == 2
        assert db.get(DocumentProcessingJob, stalled_id) is not None


def test_postgres_0014_outbox_skip_locked_concurrent_publishers_and_recovery(
    pg_env: dict,
) -> None:
    """Verify migration 0014 outbox FK/indexes, SKIP LOCKED relay, and concurrent recovery."""
    import threading
    import time as py_time

    from sqlalchemy.exc import IntegrityError

    from app.core.processing_queue import DispatchResult
    from app.models import OcrDispatchOutboxEvent, OutboxEventStatus
    from app.services.ocr_service import (
        publish_pending_ocr_outbox_events,
        recover_stalled_ocr_jobs,
    )

    insp = inspect(pg_env["engine"])
    assert "ocr_dispatch_outbox_events" in set(insp.get_table_names())
    outbox_indexes = {idx["name"] for idx in insp.get_indexes("ocr_dispatch_outbox_events")}
    assert {
        "ix_ocr_outbox_pending_schedule",
        "uq_ocr_outbox_active_job",
    }.issubset(outbox_indexes)
    job_cols = {col["name"] for col in insp.get_columns("document_processing_jobs")}
    assert "execution_lease_expires_at" in job_cols

    SessionFactory = pg_env["session_factory"]
    settings: Settings = pg_env["settings"]
    storage: LocalPrivateFilesystemStorage = pg_env["storage"]
    org_id: uuid.UUID = pg_env["org_id"]
    doctor_id: uuid.UUID = pg_env["doctor_id"]
    doc_id: uuid.UUID = pg_env["document_id"]
    patient_id: uuid.UUID = pg_env["patient_id"]

    # 1. Outbox event cannot exist without an associated DocumentProcessingJob (PG FK guard).
    with SessionFactory() as db:
        orphan = OcrDispatchOutboxEvent(
            job_id=uuid.uuid4(),
            organization_id=org_id,
            event_type="ocr.dispatch_requested",
            destination_queue="ocr_processing",
            celery_task_id=str(uuid.uuid4()),
            payload_json={"job_id": str(uuid.uuid4())},
            status=OutboxEventStatus.PENDING,
        )
        db.add(orphan)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # 2. Seed two queued jobs + pending outbox events (distinct docs to satisfy active index).
    with SessionFactory() as db:
        pdf_bytes = _make_text_pdf(["Hemoglobin: 14.2 g/dL"])
        doc2_id = uuid.uuid4()
        stored2 = storage.put_bytes(
            organization_id=org_id,
            patient_id=patient_id,
            document_id=doc2_id,
            extension=".pdf",
            data=pdf_bytes,
        )
        db.add(
            MedicalDocument(
                id=doc2_id,
                patient_id=patient_id,
                organization_id=org_id,
                uploaded_by_user_id=doctor_id,
                document_category=DocumentCategory.LABORATORY_REPORT,
                description="PG Outbox Doc 2",
                original_filename="pg_outbox_2.pdf",
                mime_type="application/pdf",
                file_size_bytes=stored2.size_bytes,
                sha256_checksum=stored2.sha256_checksum,
                object_storage_bucket=stored2.bucket,
                object_storage_key=stored2.object_key,
                storage_provider=stored2.storage_provider,
                document_status=DocumentStatus.ACTIVE,
                processing_status=DocumentProcessingStatus.PROCESSING,
            )
        )
        db.flush()

        for target_doc in (doc_id, doc2_id):
            job = DocumentProcessingJob(
                id=uuid.uuid4(),
                document_id=target_doc,
                organization_id=org_id,
                patient_id=patient_id,
                requested_by_user_id=doctor_id,
                purpose="clinical_review",
                status=ProcessingJobStatus.QUEUED,
                processing_stage="awaiting_broker_relay",
                celery_task_id=str(uuid.uuid4()),
                dispatcher_backend="celery_redis",
                queue_name="ocr_processing",
            )
            ob = OcrDispatchOutboxEvent(
                job_id=job.id,
                organization_id=org_id,
                event_type="ocr.dispatch_requested",
                destination_queue="ocr_processing",
                celery_task_id=job.celery_task_id or str(uuid.uuid4()),
                payload_json={"job_id": str(job.id)},
                status=OutboxEventStatus.PENDING,
                next_attempt_at=datetime.now(UTC) - timedelta(seconds=5),
            )
            db.add_all([job, ob])
        db.commit()

    # Run two concurrent outbox publishers with batch limit=1 -> SKIP LOCKED prevents doubles!
    dispatched_lock = threading.Lock()
    dispatched_jobs: list[uuid.UUID] = []

    class _SlowCapturingDispatcher(DocumentProcessingDispatcher):
        backend_name = "pg_slow_capture"

        def dispatch(self, *, job_id: uuid.UUID, worker_fn: Callable[[uuid.UUID], None]):
            py_time.sleep(0.15)
            with dispatched_lock:
                dispatched_jobs.append(job_id)
            return DispatchResult(backend_name=self.backend_name, task_id=str(job_id))

    barrier = threading.Barrier(2)
    errors: list[Exception] = []

    def _run_pub() -> None:
        try:
            barrier.wait(timeout=5)
            publish_pending_ocr_outbox_events(
                settings=settings,
                session_factory=SessionFactory,
                dispatcher=_SlowCapturingDispatcher(),
                limit=1,
            )
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=_run_pub)
    t2 = threading.Thread(target=_run_pub)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert errors == []
    assert len(dispatched_jobs) == 2
    assert len(set(dispatched_jobs)) == 2

    # 3. Concurrent duplicate execution on same job_id deduplicates candidates safely via doc lock!
    with SessionFactory() as db:
        target_job_id = dispatched_jobs[0]

    def _run_exec() -> None:
        execute_ocr_processing_job(
            target_job_id,
            settings=settings,
            session_factory=SessionFactory,
            storage_backend=storage,
        )

    e1 = threading.Thread(target=_run_exec)
    e2 = threading.Thread(target=_run_exec)
    e1.start()
    e2.start()
    e1.join(timeout=15)
    e2.join(timeout=15)

    with SessionFactory() as db:
        cands = list(
            db.scalars(
                select(ExtractedLabCandidate).where(
                    ExtractedLabCandidate.document_id == doc_id
                )
            ).all()
        )
        # Never duplicates candidates even under concurrent delivery.
        keys = [(c.page_number, c.source_text.strip()) for c in cands]
        assert len(keys) == len(set(keys))

        # 4. Concurrent stalled job recovery (SKIP LOCKED) on remaining stale doc2 job!
        job2 = db.scalar(
            select(DocumentProcessingJob).where(DocumentProcessingJob.document_id == doc2_id)
        )
        assert job2 is not None
        job2.created_at = datetime.now(UTC) - timedelta(minutes=30)
        db.commit()

    rec_barrier = threading.Barrier(2)
    rec_counts: list[int] = []
    rec_lock = threading.Lock()

    def _run_rec() -> None:
        rec_barrier.wait(timeout=5)
        with SessionFactory() as rec_db:
            doc_user = rec_db.get(User, doctor_id)
            assert doc_user is not None
            res = recover_stalled_ocr_jobs(
                rec_db,
                settings=settings,
                current_user=doc_user,
                organization_id=org_id,
                stalled_after_seconds=60,
                requeue=False,
            )
            with rec_lock:
                rec_counts.append(len(res.recovered_job_ids))

    r1 = threading.Thread(target=_run_rec)
    r2 = threading.Thread(target=_run_rec)
    r1.start()
    r2.start()
    r1.join(timeout=10)
    r2.join(timeout=10)
    assert sum(rec_counts) == 1


def test_postgres_0015_ai_summary_schema_persistence_and_revocation(pg_env: dict) -> None:
    """Verify migration 0015 schema, real PostgreSQL persistence, deletion, and consent guard."""
    from decimal import Decimal

    from app.core.test_catalogue_seed import ensure_catalogue_seeded
    from app.models import AiLabSummary, ReportValidationStatus, TestParameter
    from app.schemas.ai_summary import GenerateAiSummaryRequest
    from app.services.ai_summary_service import (
        delete_ai_summary_by_id,
        generate_patient_ai_summary,
        get_ai_summary_by_id,
    )

    insp = inspect(pg_env["engine"])
    assert "ai_lab_summaries" in set(insp.get_table_names())
    ai_indexes = {idx["name"] for idx in insp.get_indexes("ai_lab_summaries")}
    assert {
        "ix_ai_lab_summaries_patient_gen",
        "ix_ai_lab_summaries_org_patient_gen",
        "ix_ai_lab_summaries_retention",
    }.issubset(ai_indexes)

    SessionFactory = pg_env["session_factory"]
    settings: Settings = pg_env["settings"]
    org_id: uuid.UUID = pg_env["org_id"]
    doctor_id: uuid.UUID = pg_env["doctor_id"]
    patient_id: uuid.UUID = pg_env["patient_id"]
    consent_id: uuid.UUID = pg_env["consent_id"]

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        hgb = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        assert hgb is not None
        rpt = LaboratoryReport(
            patient_id=patient_id,
            organization_id=org_id,
            lab_name="PG AI Diagnostic Lab",
            report_code="PG-AI-101",
            collected_at=datetime(2026, 5, 1, 9, 0, tzinfo=UTC),
            validation_status=ReportValidationStatus.VALIDATED,
        )
        db.add(rpt)
        db.flush()
        db.add(
            TestResult(
                report_id=rpt.id,
                parameter_id=hgb.id,
                raw_parameter_name="Hemoglobin",
                numeric_value=Decimal("14.6"),
                unit="g/dL",
                original_value_text="14.6",
                original_numeric_value=Decimal("14.6"),
                original_unit="g/dL",
                is_verified=True,
                approved_at=datetime(2026, 5, 1, 10, 0, tzinfo=UTC),
            )
        )
        db.commit()

        doctor = db.get(User, doctor_id)
        assert doctor is not None
        created = generate_patient_ai_summary(
            db,
            settings=settings,
            current_user=doctor,
            patient_id=patient_id,
            request=GenerateAiSummaryRequest(),
            organization_id_header=org_id,
        )
        assert created.measurement_count == 1
        assert created.provider_name == "local_grounded"

        fetched = get_ai_summary_by_id(
            db,
            current_user=doctor,
            summary_id=created.id,
            organization_id_header=org_id,
        )
        assert fetched.id == created.id

        # Consent revocation fails closed on PostgreSQL access.
        c = db.get(PatientConsent, consent_id)
        assert c is not None
        c.status = ConsentStatus.REVOKED
        c.revoked_at = datetime.now(UTC)
        db.commit()

        with pytest.raises(AppError) as exc_info:
            get_ai_summary_by_id(
                db,
                current_user=doctor,
                summary_id=created.id,
                organization_id_header=org_id,
            )
        assert exc_info.value.error_code == "consent_required"

        # Restore & delete cleanly.
        c.status = ConsentStatus.GRANTED
        c.revoked_at = None
        db.commit()

        delete_ai_summary_by_id(
            db,
            current_user=doctor,
            summary_id=created.id,
            organization_id_header=org_id,
        )
        row = db.get(AiLabSummary, created.id)
        assert row is not None and row.deleted_at is not None and row.summary_json is None
