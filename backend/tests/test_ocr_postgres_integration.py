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
