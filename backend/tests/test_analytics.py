"""Comprehensive tests for Milestone 04C: Longitudinal Biomarker Analytics."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.test_catalogue_seed import ensure_catalogue_seeded
from app.models import (
    ConsentStatus,
    LaboratoryReport,
    Patient,
    PatientConsent,
    PatientOrganization,
    PatientOrganizationStatus,
    ReportValidationStatus,
    TestParameter,
    TestResult,
)
from tests.test_ocr import _make_text_pdf, _upload_and_wait_ocr, ocr_env  # noqa: F401


def _seed_report_with_results(
    db,
    *,
    patient_id: uuid.UUID,
    organization_id: uuid.UUID,
    lab_name: str,
    report_code: str,
    collected_at: datetime,
    results: list[dict],
) -> LaboratoryReport:
    report = LaboratoryReport(
        patient_id=patient_id,
        organization_id=organization_id,
        lab_name=lab_name,
        report_code=report_code,
        collected_at=collected_at,
        validation_status=ReportValidationStatus.VALIDATED,
    )
    db.add(report)
    db.flush()
    for row in results:
        db.add(
            TestResult(
                report_id=report.id,
                parameter_id=row.get("parameter_id"),
                raw_parameter_name=row["raw_name"],
                numeric_value=row.get("numeric_value"),
                text_value=row.get("text_value"),
                unit=row.get("unit") or "",
                original_value_text=row.get("original_value_text"),
                original_numeric_value=row.get("numeric_value"),
                original_unit=row.get("unit"),
                reference_low=row.get("reference_low"),
                reference_high=row.get("reference_high"),
                reference_range_text=row.get("reference_range_text"),
                printed_flag=row.get("printed_flag"),
                is_verified=row.get("is_verified", True),
                approved_at=collected_at,
            )
        )
    db.flush()
    return report


def test_longitudinal_tracking_canonical_grouping_conversions_comparisons_and_flags(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    patient: Patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    patient_token = ocr_env["patient_token"]

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        pat_row = db.get(Patient, patient.id)
        assert pat_row is not None
        pat_row.sex = "female"
        pat_row.date_of_birth = date(1992, 6, 15)

        hgb = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        glu = db.scalar(select(TestParameter).where(TestParameter.code == "GLU_FASTING"))
        hba1c = db.scalar(select(TestParameter).where(TestParameter.code == "HBA1C"))
        creat = db.scalar(select(TestParameter).where(TestParameter.code == "CREAT"))
        assert hgb and glu and hba1c and creat

        # Grant patient consent in Org B as well to test patient multi-lab vs org strict isolation.
        db.add(
            PatientOrganization(
                patient_id=pat_row.id,
                organization_id=org_b.id,
                external_patient_reference="B-EXT-01",
                status=PatientOrganizationStatus.ACTIVE,
            )
        )
        db.add(
            PatientConsent(
                patient_id=pat_row.id,
                organization_id=org_b.id,
                purpose="clinical_review",
                status=ConsentStatus.GRANTED,
                granted_at=datetime.now(UTC) - timedelta(days=5),
                expires_at=datetime.now(UTC) + timedelta(days=30),
                policy_version="v1.0",
            )
        )

        t1 = datetime(2026, 1, 10, 9, 0, tzinfo=UTC)
        t2 = datetime(2026, 5, 10, 9, 0, tzinfo=UTC)
        t3 = datetime(2026, 9, 10, 9, 0, tzinfo=UTC)

        # Org A report 1 (Fasting Glucose in mmol/L -> will convert validly to mg/dL alongside t2!).
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="Org A Central Lab",
            report_code="A-2026-01",
            collected_at=t1,
            results=[
                {
                    "parameter_id": glu.id,
                    "raw_name": "FBS",
                    "numeric_value": Decimal("5.0"),
                    "original_value_text": "5.0",
                    "unit": "mmol/L",
                },
                {
                    "parameter_id": hgb.id,
                    "raw_name": "Hb",
                    "numeric_value": Decimal("14.2"),
                    "original_value_text": "14.2",
                    "unit": "g/dL",
                },
                # Unmapped historical marker stays preserved safely with parameter_id=None.
                {
                    "parameter_id": None,
                    "raw_name": "Legacy Assay Z",
                    "numeric_value": Decimal("21.0"),
                    "original_value_text": "21.0",
                    "unit": "IU/mL",
                },
                # Unverified result (is_verified=False) MUST be excluded!
                {
                    "parameter_id": creat.id,
                    "raw_name": "Creatinine",
                    "numeric_value": Decimal("1.1"),
                    "original_value_text": "1.1",
                    "unit": "mg/dL",
                    "is_verified": False,
                },
            ],
        )

        # Org A report 2 (Fasting Glucose in mg/dL -> +60% relative increase >= 25% threshold,
        # plus HGB rising across 3 points if we add t3; and Creatinine with missing unit!).
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="Org A Lipid & Renal Annex",
            report_code="A-2026-05",
            collected_at=t2,
            results=[
                {
                    "parameter_id": glu.id,
                    "raw_name": "Fasting Glucose",
                    "numeric_value": Decimal("135"),
                    "original_value_text": "135",
                    "unit": "mg/dL",
                    "reference_low": Decimal("70"),
                    "reference_high": Decimal("99"),
                    "reference_range_text": "70 - 99",
                    "printed_flag": "H",
                },
                {
                    "parameter_id": hgb.id,
                    "raw_name": "Hemoglobin",
                    "numeric_value": Decimal("13.0"),
                    "original_value_text": "13.0",
                    "unit": "g/dL",
                },
                {
                    "parameter_id": creat.id,
                    "raw_name": "Creatinine",
                    "numeric_value": Decimal("1.0"),
                    "original_value_text": "1.0",
                    "unit": "mg/dL",
                },
            ],
        )

        # Org A report 3 (t3) -> HGB drops again for 3-point downward monotonic sequence!
        # Plus Creatinine with MISSING unit -> must mark CREAT series unit_compatible=False!
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="Org A Central Lab",
            report_code="A-2026-09",
            collected_at=t3,
            results=[
                {
                    "parameter_id": hgb.id,
                    "raw_name": "Hemoglobin",
                    "numeric_value": Decimal("11.8"),
                    "original_value_text": "11.8",
                    "unit": "g/dL",
                },
                {
                    "parameter_id": creat.id,
                    "raw_name": "Creatinine",
                    "numeric_value": Decimal("1.2"),
                    "original_value_text": "1.2",
                    "unit": "",
                },
            ],
        )

        # Org B report (should be visible to OWNING PATIENT multi-lab, but NEVER to Org A doctor!).
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_b.id,
            lab_name="Org B Partner Lab",
            report_code="B-2026-08",
            collected_at=datetime(2026, 8, 1, 10, 0, tzinfo=UTC),
            results=[
                {
                    "parameter_id": hba1c.id,
                    "raw_name": "HbA1c",
                    "numeric_value": Decimal("6.2"),
                    "original_value_text": "6.2",
                    "unit": "%",
                }
            ],
        )
        db.commit()

    # 1. Verify Org A doctor sees ONLY Org A results (3 canonical groups: HGB, GLU_FASTING, CREAT;
    #    excludes Org B's HbA1c and excludes is_verified=False Creatinine 1.1!).
    org_a_overview = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert org_a_overview.status_code == 200
    body = org_a_overview.json()
    assert body["scope_mode"] == "organization_scoped"
    assert body["total_verified_results"] == 8  # 7 canonical + 1 unmapped in Org A
    assert body["unmapped_result_count"] == 1
    assert body["unmapped_results"][0]["raw_parameter_name"] == "Legacy Assay Z"

    by_code = {s["canonical_code"]: s for s in body["series"]}
    assert set(by_code.keys()) == {"HGB", "GLU_FASTING", "CREAT"}
    assert "HBA1C" not in by_code  # Strict tenant isolation!

    # GLU_FASTING: 5.0 mmol/L validly converted to 90.0780 mg/dL alongside 135 mg/dL;
    # Original value & unit preserved verbatim on t1 point!
    glu_series = by_code["GLU_FASTING"]
    assert glu_series["unit_compatible"] is True
    assert glu_series["display_unit"] == "mg/dL"
    assert glu_series["measurements"][0]["original_value_text"] == "5.0"
    assert glu_series["measurements"][0]["original_unit"] == "mmol/L"
    assert glu_series["measurements"][0]["unit_conversion_applied"] is True
    assert glu_series["comparison"]["comparison_status"] == "compared"
    assert glu_series["comparison"]["direction"] == "increased"
    assert Decimal(str(glu_series["comparison"]["absolute_difference"])) > Decimal("44")
    glu_flag_types = {f["flag_type"] for f in glu_series["flags"]}
    assert {"outside_reference_interval", "large_consecutive_change"}.issubset(glu_flag_types)
    for flag in glu_series["flags"]:
        assert "diagnosis" in flag["non_diagnostic_notice"].lower()

    # HGB: 14.2 -> 13.0 -> 11.8 triggers 3-point downward monotonic trend flag cleanly!
    hgb_series = by_code["HGB"]
    assert any(f["flag_type"] == "monotone_consecutive_trend" for f in hgb_series["flags"])

    # CREAT: contains 1 measurement with missing unit + excludes unverified 1.1 -> incompatible!
    creat_series = by_code["CREAT"]
    assert creat_series["measurement_count"] == 2
    assert creat_series["unit_compatible"] is False
    assert creat_series["comparison"]["comparison_status"] == "incompatible_units"

    # 2. Owning patient via /patients/me/overview sees BOTH Org A and Org B (including HbA1c)!
    pat_overview = client.get(
        "/api/v1/analytics/patients/me/overview",
        headers={"Authorization": f"Bearer {patient_token}"},
    )
    assert pat_overview.status_code == 200
    pat_codes = {s["canonical_code"] for s in pat_overview.json()["series"]}
    assert {"HGB", "GLU_FASTING", "CREAT", "HBA1C"} == pat_codes

    # 3. Date-range and category filters work cleanly.
    filtered = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        params={"category_slug": "blood_glucose", "start_date": "2026-04-01"},
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert filtered.status_code == 200
    assert len(filtered.json()["series"]) == 1
    assert filtered.json()["series"][0]["measurement_count"] == 1


def test_reference_interval_age_sex_uncertainty_and_missing_handling(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        pat_row = db.get(Patient, patient.id)
        assert pat_row is not None
        pat_row.sex = "female"
        pat_row.date_of_birth = date(1990, 1, 1)  # 36 yrs in 2026

        hgb = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        alt = db.scalar(select(TestParameter).where(TestParameter.code == "ALT"))
        tsh = db.scalar(select(TestParameter).where(TestParameter.code == "TSH"))
        assert hgb and alt and tsh
        hgb_id, tsh_id, alt_id = hgb.id, tsh.id, alt.id

        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="Org A Mixed Lab",
            report_code="IV-TEST-1",
            collected_at=datetime(2026, 6, 1, 9, 0, tzinfo=UTC),
            results=[
                {
                    "parameter_id": hgb_id,
                    "raw_name": "Hemoglobin",
                    "numeric_value": Decimal("12.8"),
                    "original_value_text": "12.8",
                    "unit": "g/dL",
                },
                {
                    "parameter_id": tsh_id,
                    "raw_name": "TSH",
                    "numeric_value": Decimal("4.2"),
                    "original_value_text": "4.2",
                    "unit": "mIU/L",
                },
                {
                    "parameter_id": alt_id,
                    "raw_name": "ALT",
                    "numeric_value": Decimal("32"),
                    "original_value_text": "32",
                    "unit": "U/L",
                },
            ],
        )
        db.commit()

    # Create sex-specific HGB intervals in Org A: Female (12.0-15.5) vs Male (13.5-17.5).
    for sex_val, low, high in [("female", "12.0", "15.5"), ("male", "13.5", "17.5")]:
        assert (
            client.post(
                "/api/v1/catalogue/reference-intervals",
                headers={
                    "Authorization": f"Bearer {doc_token}",
                    "X-Organization-Id": str(org_a.id),
                },
                json={
                    "parameter_id": str(hgb_id),
                    "laboratory_name": "Org A Sex-Aware Lab",
                    "unit": "g/dL",
                    "sex_applicability": sex_val,
                    "reference_low": float(low),
                    "reference_high": float(high),
                },
            ).status_code
            == 201
        )

    # Create two overlapping TSH intervals for Org A -> uncertain (must NOT auto-classify!).
    for lab_n, hi in [("TSH Analyzer 1", 4.0), ("TSH Analyzer 2", 4.5)]:
        assert (
            client.post(
                "/api/v1/catalogue/reference-intervals",
                headers={
                    "Authorization": f"Bearer {doc_token}",
                    "X-Organization-Id": str(org_a.id),
                },
                json={
                    "parameter_id": str(tsh_id),
                    "laboratory_name": lab_n,
                    "unit": "mIU/L",
                    "sex_applicability": "all",
                    "reference_low": 0.4,
                    "reference_high": hi,
                },
            ).status_code
            == 201
        )

    res = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    ).json()
    by_code = {s["canonical_code"]: s for s in res["series"]}

    # HGB selected Female 12.0-15.5 -> evaluated within_reference!
    hgb_eval = by_code["HGB"]["latest_measurement"]["reference_evaluation"]
    assert hgb_eval["status"] == "evaluated"
    assert hgb_eval["sex_applicability"] == "female"
    assert hgb_eval["position"] == "within_reference"

    # TSH overlapping -> uncertain, unclassified!
    tsh_eval = by_code["TSH"]["latest_measurement"]["reference_evaluation"]
    assert tsh_eval["status"] == "uncertain"
    assert tsh_eval["position"] == "unclassified"

    # ALT has no interval -> missing, never invented!
    alt_eval = by_code["ALT"]["latest_measurement"]["reference_evaluation"]
    assert alt_eval["status"] == "missing"
    assert alt_eval["position"] == "unclassified"


def test_analytics_excludes_unconfirmed_ocr_enforces_consent_isolation_and_empty_state(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    other_doc_token = ocr_env["other_doc_token"]
    other_patient_token = ocr_env["other_patient_token"]
    consent = ocr_env["consent"]

    # 1. Empty historical records returns clean empty overview (total=0, series=[]).
    empty_resp = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert empty_resp.status_code == 200
    assert empty_resp.json()["total_verified_results"] == 0
    assert empty_resp.json()["series"] == []

    # 2. Upload OCR PDF & run extraction, leaving candidates PENDING (NOT approved).
    pdf_bytes = _make_text_pdf(["Hemoglobin: 13.5 g/dL (13.0-17.0)"])
    up = client.post(
        f"/api/v1/organizations/{org_a.id}/patients/{patient.id}/documents",
        headers={"Authorization": f"Bearer {doc_token}"},
        data={"document_category": "laboratory_report"},
        files={"file": ("pending_only.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 201
    doc_id = up.json()["id"]
    assert (
        client.post(
            f"/api/v1/documents/{doc_id}/process",
            headers={"Authorization": f"Bearer {doc_token}"},
        ).status_code
        == 202
    )
    # Analytics must exclude pending/unconfirmed OCR candidates (total_verified_results == 0).
    still_empty = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert still_empty.status_code == 200
    assert still_empty.json()["total_verified_results"] == 0

    # 3. Other patient & cross-tenant doctor are denied cleanly with 403.
    assert (
        client.get(
            f"/api/v1/analytics/patients/{patient.id}/overview",
            headers={"Authorization": f"Bearer {other_patient_token}"},
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/analytics/patients/{patient.id}/overview",
            headers={
                "Authorization": f"Bearer {other_doc_token}",
                "X-Organization-Id": str(org_b.id),
            },
        ).status_code
        == 403
    )

    # 4. Consent revocation immediately blocks doctor access (403 consent_required).
    with SessionFactory() as db:
        from app.models import PatientConsent

        c_row = db.get(PatientConsent, consent.id)
        assert c_row is not None
        c_row.status = ConsentStatus.REVOKED
        c_row.revoked_at = datetime.now(UTC)
        db.commit()

    revoked_resp = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert revoked_resp.status_code == 403
    assert revoked_resp.json()["error"]["code"] == "consent_required"


def test_mathematical_patterns_zero_negative_adjacent_and_configurable_thresholds(
    ocr_env: dict,  # noqa: F811
    monkeypatch,
) -> None:
    """Verify zero/negative math, adjacent monotone/step checks, and configurable thresholds."""
    from app.core.config import Settings, get_settings
    from app.services.analytics_service import get_patient_analytics_overview

    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doctor = ocr_env["doctor"]
    doc_token = ocr_env["doctor_token"]

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        glu = db.scalar(select(TestParameter).where(TestParameter.code == "GLU_FASTING"))
        hgb = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        sodium = db.scalar(select(TestParameter).where(TestParameter.code == "NA"))
        potassium = db.scalar(select(TestParameter).where(TestParameter.code == "K"))
        assert glu and hgb and sodium and potassium

        t1 = datetime(2025, 1, 1, 9, 0, tzinfo=UTC)
        t2 = datetime(2025, 4, 1, 9, 0, tzinfo=UTC)
        t3 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)  # > 365 day gap from t2
        t4 = datetime(2026, 7, 1, 9, 0, tzinfo=UTC)

        # Report 1: zero baseline, negative value, glucose mmol/L, and HGB start
        _seed_report_with_results(
            db,
            patient_id=patient.id,
            organization_id=org_a.id,
            lab_name="Math Edge Lab",
            report_code="MATH-1",
            collected_at=t1,
            results=[
                {
                    "parameter_id": sodium.id,
                    "raw_name": "Zero Base Test",
                    "numeric_value": Decimal("0"),
                    "original_value_text": "0",
                    "unit": "mEq/L",
                },
                {
                    "parameter_id": potassium.id,
                    "raw_name": "Signed Delta",
                    "numeric_value": Decimal("-10.0"),
                    "original_value_text": "-10.0",
                    "unit": "mEq/L",
                },
                {
                    "parameter_id": hgb.id,
                    "raw_name": "HGB",
                    "numeric_value": Decimal("11.0"),
                    "original_value_text": "11.0",
                    "unit": "g/dL",
                },
                {
                    "parameter_id": glu.id,
                    "raw_name": "Fasting Glucose",
                    "numeric_value": Decimal("5.0"),
                    "original_value_text": "5.0",
                    "unit": "mmol/L",
                },
            ],
        )

        # Report 2: Sodium 5 (from 0 -> pct undefined), Potassium -5 (from -10 -> +50%),
        # HGB qualitative intermediate ("Hemolyzed" -> breaks numeric adjacency!), Glucose 100 mg/dL
        _seed_report_with_results(
            db,
            patient_id=patient.id,
            organization_id=org_a.id,
            lab_name="Math Edge Lab",
            report_code="MATH-2",
            collected_at=t2,
            results=[
                {
                    "parameter_id": sodium.id,
                    "raw_name": "Zero Base Test",
                    "numeric_value": Decimal("5"),
                    "original_value_text": "5",
                    "unit": "mEq/L",
                },
                {
                    "parameter_id": potassium.id,
                    "raw_name": "Signed Delta",
                    "numeric_value": Decimal("-5.0"),
                    "original_value_text": "-5.0",
                    "unit": "mEq/L",
                },
                {
                    "parameter_id": hgb.id,
                    "raw_name": "HGB",
                    "numeric_value": None,
                    "text_value": "Hemolyzed",
                    "original_value_text": "Hemolyzed",
                    "unit": "g/dL",
                },
                {
                    "parameter_id": glu.id,
                    "raw_name": "Fasting Glucose",
                    "numeric_value": Decimal("100"),
                    "original_value_text": "100",
                    "unit": "mg/dL",
                },
            ],
        )

        # Report 3 (+14 months gap > 365 days) & Report 4: HGB 14.5 & 15.0 (NOT 3 adjacent numeric!)
        _seed_report_with_results(
            db,
            patient_id=patient.id,
            organization_id=org_a.id,
            lab_name="Math Edge Lab",
            report_code="MATH-3",
            collected_at=t3,
            results=[
                {
                    "parameter_id": hgb.id,
                    "raw_name": "HGB",
                    "numeric_value": Decimal("14.5"),
                    "original_value_text": "14.5",
                    "unit": "g/dL",
                },
                {
                    "parameter_id": glu.id,
                    "raw_name": "Fasting Glucose",
                    "numeric_value": Decimal("130"),
                    "original_value_text": "130",
                    "unit": "mg/dL",
                },
            ],
        )
        _seed_report_with_results(
            db,
            patient_id=patient.id,
            organization_id=org_a.id,
            lab_name="Math Edge Lab",
            report_code="MATH-4",
            collected_at=t4,
            results=[
                {
                    "parameter_id": hgb.id,
                    "raw_name": "HGB",
                    "numeric_value": Decimal("15.0"),
                    "original_value_text": "15.0",
                    "unit": "g/dL",
                },
            ],
        )
        db.commit()

    overview = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert overview.status_code == 200
    by_code = {s["canonical_code"]: s for s in overview.json()["series"]}

    # Zero baseline: diff=5, percentage_change=None, explanatory note set, zero-div never crashes.
    na_comp = by_code["NA"]["comparison"]
    assert na_comp["comparison_status"] == "compared"
    assert Decimal(str(na_comp["absolute_difference"])) == Decimal("5.0000")
    assert na_comp["percentage_change"] is None
    assert "equals zero" in na_comp["percentage_change_note"].lower()

    # Negative values: -10 -> -5 yields +5 diff, +50.00%, increased, 50% step flag triggered.
    k_comp = by_code["K"]["comparison"]
    assert Decimal(str(k_comp["absolute_difference"])) == Decimal("5.0000")
    assert Decimal(str(k_comp["percentage_change"])) == Decimal("50.00")
    assert k_comp["direction"] == "increased"
    assert any(f["flag_type"] == "large_consecutive_change" for f in by_code["K"]["flags"])

    # HGB has qualitative reading at t2 between 11.0 (t1) and 14.5 (t3), 15.0 (t4):
    # must NOT falsely emit monotone_consecutive_trend or large_consecutive_change across t2!
    hgb_flag_types = {f["flag_type"] for f in by_code["HGB"]["flags"]}
    assert "monotone_consecutive_trend" not in hgb_flag_types
    assert "large_consecutive_change" not in hgb_flag_types
    assert "sparse_or_missing_history" in hgb_flag_types
    sparse_flags = [
        f for f in by_code["HGB"]["flags"] if f["flag_type"] == "sparse_or_missing_history"
    ]
    assert any("does not imply disease" in f["explanation"].lower() for f in sparse_flags)

    # GLU_FASTING point 0 had mmol/L -> converted to mg/dL with traceable conversion_provenance!
    glu_pt0 = by_code["GLU_FASTING"]["measurements"][0]
    assert glu_pt0["unit_conversion_applied"] is True
    assert glu_pt0["original_value_text"] == "5.0"
    assert glu_pt0["original_unit"] == "mmol/L"
    assert glu_pt0["conversion_provenance"] is not None
    assert "formula_description" in glu_pt0["conversion_provenance"]
    assert glu_pt0["conversion_provenance"]["to_unit"] == "mg/dL"

    # Configurable heuristic override (60% change threshold -> suppresses 50% K shift).
    monkeypatch.setenv("ANALYTICS_CONSECUTIVE_CHANGE_THRESHOLD", "0.60")
    monkeypatch.setenv("ANALYTICS_SPARSE_GAP_DAYS", "30")
    get_settings.cache_clear()
    custom_settings = Settings()
    with SessionFactory() as db:
        from app.models import User

        doc_user = db.get(User, doctor.id)
        assert doc_user is not None
        custom_res = get_patient_analytics_overview(
            db,
            current_user=doc_user,
            patient_id=patient.id,
            organization_id_header=org_a.id,
            settings=custom_settings,
        )
    get_settings.cache_clear()
    custom_by_code = {s.canonical_code: s for s in custom_res.series}
    assert not any(
        f.flag_type == "large_consecutive_change" for f in custom_by_code["K"].flags
    )
    assert any(
        f.flag_type == "sparse_or_missing_history" for f in custom_by_code["NA"].flags
    )


def test_reference_interval_hardening_all_demographic_unit_and_lab_edge_cases(
    ocr_env: dict,  # noqa: F811
) -> None:
    """Verify linked/converted/printed intervals and uncertainty preservation on all gaps."""
    from app.models import LabReferenceInterval

    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        pat_row = db.get(Patient, patient.id)
        assert pat_row is not None
        # Deliberately omit date_of_birth and set ambiguous sex!
        pat_row.date_of_birth = None
        pat_row.sex = "unknown"

        glu = db.scalar(select(TestParameter).where(TestParameter.code == "GLU_FASTING"))
        hgb = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        alt = db.scalar(select(TestParameter).where(TestParameter.code == "ALT"))
        ast = db.scalar(select(TestParameter).where(TestParameter.code == "AST"))
        chol = db.scalar(select(TestParameter).where(TestParameter.code == "CHOL_TOTAL"))
        tsh = db.scalar(select(TestParameter).where(TestParameter.code == "TSH"))
        creat = db.scalar(select(TestParameter).where(TestParameter.code == "CREAT"))
        assert glu and hgb and alt and ast and chol and tsh and creat

        # Explicit linked interval in mg/dL (matches Glucose mmol/L via conversion).
        linked_glu_iv = LabReferenceInterval(
            organization_id=org_a.id,
            parameter_id=glu.id,
            laboratory_name="Linked Lab",
            unit="mg/dL",
            sex_applicability="all",
            reference_low=Decimal("70"),
            reference_high=Decimal("99"),
            is_active=True,
        )
        # Org intervals:
        # - CHOL_TOTAL has age-restricted interval (patient DOB=None) + generic 'all' -> uncertain.
        age_chol_iv = LabReferenceInterval(
            organization_id=org_a.id,
            parameter_id=chol.id,
            laboratory_name="BioLab",
            unit="mg/dL",
            sex_applicability="all",
            age_min_years=Decimal("18"),
            age_max_years=Decimal("65"),
            reference_low=Decimal("120"),
            reference_high=Decimal("199"),
            is_active=True,
        )
        all_chol_iv = LabReferenceInterval(
            organization_id=org_a.id,
            parameter_id=chol.id,
            laboratory_name="BioLab",
            unit="mg/dL",
            sex_applicability="all",
            reference_low=Decimal("100"),
            reference_high=Decimal("200"),
            is_active=True,
        )
        # - HGB has female sex-restricted interval while patient sex='unknown' -> uncertain!
        sex_hgb_iv = LabReferenceInterval(
            organization_id=org_a.id,
            parameter_id=hgb.id,
            laboratory_name="BioLab",
            unit="g/dL",
            sex_applicability="female",
            reference_low=Decimal("12.0"),
            reference_high=Decimal("15.5"),
            is_active=True,
        )
        # - AST has org interval in 'U/L' while report lab_name='' -> uncertain.
        ast_iv = LabReferenceInterval(
            organization_id=org_a.id,
            parameter_id=ast.id,
            laboratory_name="Named Assay Lab",
            unit="U/L",
            sex_applicability="all",
            reference_low=Decimal("10"),
            reference_high=Decimal("40"),
            is_active=True,
        )
        # - CREAT has mg/dL interval while single measurement is reported in umol/L.
        creat_iv = LabReferenceInterval(
            organization_id=org_a.id,
            parameter_id=creat.id,
            laboratory_name="Renal Lab",
            unit="mg/dL",
            sex_applicability="all",
            reference_low=Decimal("0.6"),
            reference_high=Decimal("1.3"),
            is_active=True,
        )
        db.add_all([linked_glu_iv, age_chol_iv, all_chol_iv, sex_hgb_iv, ast_iv, creat_iv])
        db.flush()

        dt = datetime(2026, 6, 15, 8, 0, tzinfo=UTC)
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="BioLab",
            report_code="IV-HARDEN-1",
            collected_at=dt,
            results=[
                # 1. Linked interval in mg/dL, result reported in mmol/L (5.0 -> 90.08 mg/dL)
                {
                    "parameter_id": glu.id,
                    "raw_name": "Glucose",
                    "numeric_value": Decimal("5.0"),
                    "original_value_text": "5.0",
                    "unit": "mmol/L",
                },
                # 2. Age missing + generic all -> uncertain
                {
                    "parameter_id": chol.id,
                    "raw_name": "Cholesterol",
                    "numeric_value": Decimal("180"),
                    "original_value_text": "180",
                    "unit": "mg/dL",
                },
                # 3. Sex ambiguous ('unknown') -> uncertain
                {
                    "parameter_id": hgb.id,
                    "raw_name": "Hemoglobin",
                    "numeric_value": Decimal("13.2"),
                    "original_value_text": "13.2",
                    "unit": "g/dL",
                },
                # 4. Unconvertible unit ('kU/L') with printed range -> uses printed range.
                {
                    "parameter_id": alt.id,
                    "raw_name": "ALT",
                    "numeric_value": Decimal("0.08"),
                    "original_value_text": "0.08",
                    "unit": "kU/L",
                    "reference_low": Decimal("0.01"),
                    "reference_high": Decimal("0.04"),
                    "reference_range_text": "0.01 - 0.04",
                },
                # 5. TSH has no intervals at all -> missing
                {
                    "parameter_id": tsh.id,
                    "raw_name": "TSH",
                    "numeric_value": Decimal("2.1"),
                    "original_value_text": "2.1",
                    "unit": "mIU/L",
                },
            ],
        )
        # Bind linked_glu_iv explicitly to the Glucose result row
        glu_res = db.scalar(
            select(TestResult).where(TestResult.parameter_id == glu.id)
        )
        assert glu_res is not None
        glu_res.lab_reference_interval_id = linked_glu_iv.id

        # Separate report with missing laboratory name ('') for AST (no printed range -> uncertain!)
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="",
            report_code="IV-NOLAB-2",
            collected_at=dt + timedelta(hours=1),
            results=[
                {
                    "parameter_id": ast.id,
                    "raw_name": "AST",
                    "numeric_value": Decimal("22"),
                    "original_value_text": "22",
                    "unit": "U/L",
                },
            ],
        )
        # Report with Creatinine in umol/L (88.4 -> ~1.0 mg/dL, within [0.6, 1.3] mg/dL).
        _seed_report_with_results(
            db,
            patient_id=pat_row.id,
            organization_id=org_a.id,
            lab_name="Renal Lab",
            report_code="IV-CONV-3",
            collected_at=dt + timedelta(hours=2),
            results=[
                {
                    "parameter_id": creat.id,
                    "raw_name": "Creatinine",
                    "numeric_value": Decimal("88.4"),
                    "original_value_text": "88.4",
                    "unit": "µmol/L",
                },
            ],
        )
        db.commit()

    res = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert res.status_code == 200
    by_code = {s["canonical_code"]: s for s in res.json()["series"]}

    glu_ev = by_code["GLU_FASTING"]["latest_measurement"]["reference_evaluation"]
    assert glu_ev["status"] == "evaluated"
    assert glu_ev["source"] == "linked_lab_interval"
    assert glu_ev["position"] == "within_reference"

    chol_ev = by_code["CHOL_TOTAL"]["latest_measurement"]["reference_evaluation"]
    assert chol_ev["status"] == "uncertain"
    assert chol_ev["position"] == "unclassified"

    hgb_ev = by_code["HGB"]["latest_measurement"]["reference_evaluation"]
    assert hgb_ev["status"] == "uncertain"
    assert hgb_ev["position"] == "unclassified"

    alt_ev = by_code["ALT"]["latest_measurement"]["reference_evaluation"]
    assert alt_ev["status"] == "evaluated"
    assert alt_ev["source"] == "report_printed_range"
    assert alt_ev["position"] == "above_reference"

    ast_ev = by_code["AST"]["latest_measurement"]["reference_evaluation"]
    assert ast_ev["status"] == "uncertain"
    assert ast_ev["position"] == "unclassified"

    creat_ev = by_code["CREAT"]["latest_measurement"]["reference_evaluation"]
    assert creat_ev["status"] == "evaluated"
    assert creat_ev["source"] == "org_lab_interval"
    assert creat_ev["position"] == "within_reference"

    tsh_ev = by_code["TSH"]["latest_measurement"]["reference_evaluation"]
    assert tsh_ev["status"] == "missing"
    assert tsh_ev["position"] == "unclassified"


def test_analytics_org_admin_vs_viewer_rbac_log_redaction_and_pagination(
    ocr_env: dict,  # noqa: F811
) -> None:
    """Verify ORG_ADMIN analytics read, VIEWER deny, rejected exclusion, & redaction."""
    from app.core.config import get_settings
    from app.core.logging import _redact_mapping
    from app.core.security import create_access_token, hash_password
    from app.models import (
        AuthSession,
        MembershipStatus,
        OrganizationMembership,
        OrganizationRole,
        User,
        UserRole,
    )

    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient: Patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]
    viewer_token = ocr_env["viewer_token"]

    with SessionFactory() as db:
        ensure_catalogue_seeded(db)
        hgb = db.scalar(select(TestParameter).where(TestParameter.code == "HGB"))
        assert hgb

        # Create an ORG_ADMIN in Org A
        admin_user = User(
            email="orgadmin.analytics@example.org",
            full_name="Org Admin User",
            role=UserRole.ADMIN,
            password_hash=hash_password("StrongTestPass!123"),
            is_active=True,
        )
        db.add(admin_user)
        db.flush()
        db.add(
            OrganizationMembership(
                user_id=admin_user.id,
                organization_id=org_a.id,
                role=OrganizationRole.ORG_ADMIN,
                status=MembershipStatus.ACTIVE,
            )
        )
        sess = AuthSession(
            user_id=admin_user.id,
            expires_at=datetime.now(UTC) + timedelta(hours=2),
        )
        db.add(sess)
        db.flush()
        admin_token, _ = create_access_token(
            user_id=admin_user.id,
            session_id=sess.id,
            role=admin_user.role,
            settings=get_settings(),
        )

        # Seed 3 verified results and 1 REJECTED report (must be excluded!).
        for idx, val in enumerate([Decimal("13.1"), Decimal("13.5"), Decimal("13.9")]):
            _seed_report_with_results(
                db,
                patient_id=patient.id,
                organization_id=org_a.id,
                lab_name="Org A Central Lab",
                report_code=f"PG-OK-{idx}",
                collected_at=datetime(2026, 2 + idx, 10, 9, 0, tzinfo=UTC),
                results=[
                    {
                        "parameter_id": hgb.id,
                        "raw_name": "Hemoglobin",
                        "numeric_value": val,
                        "original_value_text": str(val),
                        "unit": "g/dL",
                    }
                ],
            )
        rejected_rep = LaboratoryReport(
            patient_id=patient.id,
            organization_id=org_a.id,
            lab_name="Org A Central Lab",
            report_code="PG-REJECTED",
            collected_at=datetime(2026, 8, 1, 9, 0, tzinfo=UTC),
            validation_status=ReportValidationStatus.REJECTED,
        )
        db.add(rejected_rep)
        db.flush()
        db.add(
            TestResult(
                report_id=rejected_rep.id,
                parameter_id=hgb.id,
                raw_parameter_name="Hemoglobin",
                numeric_value=Decimal("19.9"),
                unit="g/dL",
                original_value_text="19.9",
                original_numeric_value=Decimal("19.9"),
                original_unit="g/dL",
                is_verified=True,
            )
        )
        db.commit()

    # 1. ORG_ADMIN has read-only analytics access when consent holds,
    #    while clinical OCR sign-off remains forbidden for ORG_ADMIN.
    admin_resp = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {admin_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert admin_resp.status_code == 200
    assert admin_resp.json()["total_verified_results"] == 3  # REJECTED report excluded!

    # Ensure ORG_ADMIN cannot clinically approve OCR candidates (distinct role boundary).
    doc_id, _job = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="role_boundary.pdf",
        content=_make_text_pdf(["Hemoglobin: 14.0 g/dL (12.0-16.0)"]),
        mime_type="application/pdf",
    )
    cands = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"]
    assert len(cands) == 1
    admin_approve = client.post(
        f"/api/v1/extracted-results/{cands[0]['id']}/approve",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert admin_approve.status_code == 403
    assert admin_approve.json()["error"]["code"] == "insufficient_organization_role"

    # 2. VIEWER is blocked even with consent (403).
    viewer_resp = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        headers={"Authorization": f"Bearer {viewer_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert viewer_resp.status_code == 403

    # 3. Invalid date range fails cleanly with 400 invalid_date_range without leaking PHI.
    bad_dates = client.get(
        f"/api/v1/analytics/patients/{patient.id}/overview",
        params={"start_date": "2026-09-01", "end_date": "2026-01-01"},
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert bad_dates.status_code == 400
    assert bad_dates.json()["error"]["code"] == "invalid_date_range"

    # 4. Paginated /results works accurately descending chronologically with offset & limit.
    page1 = client.get(
        f"/api/v1/analytics/patients/{patient.id}/results",
        params={"limit": 2, "offset": 0},
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert page1.status_code == 200
    p1_json = page1.json()
    assert p1_json["total"] == 3
    assert len(p1_json["items"]) == 2
    assert p1_json["items"][0]["original_value_text"] == "13.9"

    page2 = client.get(
        f"/api/v1/analytics/patients/{patient.id}/results",
        params={"limit": 2, "offset": 2},
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
    )
    assert page2.status_code == 200
    assert len(page2.json()["items"]) == 1
    assert page2.json()["items"][0]["original_value_text"] == "13.1"

    # 5. Structured logging redacts all analytics/patient PHI keys.
    redacted = _redact_mapping(
        {
            "patient_id": str(patient.id),
            "mrn": "LS-SECRET-MRN",
            "full_name": "Jane Doe",
            "sex": "female",
            "raw_parameter_name": "Hemoglobin",
            "original_value_text": "13.9",
            "comparable_numeric_value": "13.9",
        }
    )
    assert redacted["patient_id"] == str(patient.id)
    sensitive_subset = (
        "mrn",
        "full_name",
        "sex",
        "raw_parameter_name",
        "original_value_text",
        "comparable_numeric_value",
    )
    for k in sensitive_subset:
        assert redacted[k] == "[REDACTED]"
