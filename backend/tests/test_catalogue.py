"""Comprehensive tests for Milestone 04B: Laboratory Test Catalogue & Standardization."""

import uuid
from decimal import Decimal

from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models import (
    AuditLog,
    LaboratoryReport,
    MembershipStatus,
    OrganizationMembership,
    OrganizationRole,
    TestParameter,
    TestResult,
    UserRole,
)
from tests.test_ocr import (
    _create_user_and_login,
    _make_text_pdf,
    _upload_and_wait_ocr,
    ocr_env,  # noqa: F401
)


def test_canonical_catalogue_categories_search_and_no_invented_ranges(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    doc_token = ocr_env["doctor_token"]

    cats_resp = client.get(
        "/api/v1/catalogue/categories",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert cats_resp.status_code == status.HTTP_200_OK
    cat_names = {c["name"] for c in cats_resp.json()}
    expected_categories = {
        "Complete Blood Count (CBC)",
        "Blood Glucose",
        "Lipid Profile",
        "Liver Function",
        "Kidney Function",
        "Thyroid Function",
        "Urine Analysis",
        "Electrolytes",
        "Inflammatory Markers",
    }
    assert expected_categories.issubset(cat_names)

    # Search by alias (case-insensitive) -> finds ALT via "sgpt" and Fasting Glucose via "FBS".
    sgpt_search = client.get(
        "/api/v1/catalogue/tests",
        params={"q": "sgpt"},
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert sgpt_search.status_code == 200
    assert any(item["code"] == "ALT" for item in sgpt_search.json()["items"])

    fbs_search = client.get(
        "/api/v1/catalogue/tests",
        params={"q": "fbs"},
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert fbs_search.status_code == 200
    assert any(item["code"] == "GLU_FASTING" for item in fbs_search.json()["items"])

    # Filter by category_slug
    renal = client.get(
        "/api/v1/catalogue/tests",
        params={"category_slug": "kidney_function"},
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert renal.status_code == 200
    assert {"CREAT", "UREA", "EGFR"}.issubset({i["code"] for i in renal.json()["items"]})

    # Seeded canonical parameters must NOT invent clinically authoritative reference ranges.
    with SessionFactory() as db:
        seeded = db.scalars(
            select(TestParameter).where(TestParameter.code.in_(["GLU_FASTING", "ALT", "CREAT"]))
        ).all()
        assert len(seeded) == 3
        for param in seeded:
            assert param.reference_low is None
            assert param.reference_high is None


def test_alias_matching_case_insensitivity_ambiguity_and_unmatched(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    doc_token = ocr_env["doctor_token"]

    cases = [
        ("  fbs ", "GLU_FASTING", "suggested"),
        ("sgpt", "ALT", "suggested"),
        ("SGOT", "AST", "suggested"),
        ("Hb", "HGB", "suggested"),
        ("tlc", "WBC", "suggested"),
    ]
    for raw_label, expected_code, expected_status in cases:
        resp = client.post(
            "/api/v1/catalogue/suggest-match",
            headers={"Authorization": f"Bearer {doc_token}"},
            json={"raw_test_name": raw_label, "unit": "mg/dl", "is_numeric": True},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["mapping_status"] == expected_status
        assert body["suggested_code"] == expected_code

    # Ambiguous alias ("Blood Sugar" matches both Fasting Glucose & Random Glucose)
    # must NEVER silently pick one winner!
    ambig = client.post(
        "/api/v1/catalogue/suggest-match",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"raw_test_name": "Blood Sugar", "unit": "mg/dL", "is_numeric": True},
    )
    assert ambig.status_code == 200
    ambig_body = ambig.json()
    assert ambig_body["mapping_status"] == "needs_manual_review"
    assert ambig_body["suggested_parameter_id"] is None
    option_codes = {opt["code"] for opt in ambig_body["candidate_options"]}
    assert {"GLU_FASTING", "GLU_RANDOM"}.issubset(option_codes)

    # Unmatched custom test remains unmapped cleanly.
    unmatched = client.post(
        "/api/v1/catalogue/suggest-match",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"raw_test_name": "Proprietary Assay X9", "unit": "AU/mL", "is_numeric": True},
    )
    assert unmatched.status_code == 200
    assert unmatched.json()["mapping_status"] == "unmapped"
    assert unmatched.json()["suggested_parameter_id"] is None


def test_unit_compatibility_and_validated_vs_invalid_conversions(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    doc_token = ocr_env["doctor_token"]

    units_resp = client.get(
        "/api/v1/catalogue/units",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert units_resp.status_code == 200
    unit_codes = {u["code"] for u in units_resp.json()}
    assert {
        "mg/dL",
        "mmol/L",
        "g/dL",
        "g/L",
        "U/L",
        "IU/L",
        "cells/µL",
        "10^3/µL",
        "10^6/µL",
        "mL/min/1.73m²",
        "%",
    }.issubset(unit_codes)

    tests_payload = client.get(
        "/api/v1/catalogue/tests",
        params={"limit": 100},
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"]
    by_code = {t["code"]: t for t in tests_payload}

    # Valid analyte-specific conversion: Fasting Glucose 5.5 mmol/L -> mg/dL
    glu_conv = client.post(
        "/api/v1/catalogue/conversions/preview",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "parameter_id": by_code["GLU_FASTING"]["id"],
            "numeric_value": "5.5",
            "is_numeric": True,
            "from_unit": "mmol/l",
            "to_unit": "mg/dL",
        },
    )
    assert glu_conv.status_code == 200
    assert Decimal(str(glu_conv.json()["converted_numeric_value"])) == Decimal("99.0858")
    assert glu_conv.json()["converted_unit"] == "mg/dL"

    # Valid scaling conversion: Hemoglobin 135 g/L -> 13.5 g/dL
    hgb_conv = client.post(
        "/api/v1/catalogue/conversions/preview",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "parameter_id": by_code["HGB"]["id"],
            "numeric_value": "135",
            "is_numeric": True,
            "from_unit": "g/L",
        },
    )
    assert hgb_conv.status_code == 200
    assert Decimal(str(hgb_conv.json()["converted_numeric_value"])) == Decimal("13.5000")

    # Invalid conversion: undefined pair (ALT U/L -> mg/dL) must fail closed!
    bad_pair = client.post(
        "/api/v1/catalogue/conversions/preview",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "parameter_id": by_code["ALT"]["id"],
            "numeric_value": "45",
            "is_numeric": True,
            "from_unit": "U/L",
            "to_unit": "mg/dL",
        },
    )
    assert bad_pair.status_code == 400
    assert bad_pair.json()["error"]["code"] == "unsupported_unit_conversion"

    # Invalid conversion: qualitative value must never convert!
    qual_conv = client.post(
        "/api/v1/catalogue/conversions/preview",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={
            "parameter_id": by_code["URINE_PROT"]["id"],
            "numeric_value": None,
            "is_numeric": False,
            "from_unit": "qualitative",
        },
    )
    assert qual_conv.status_code == 400
    assert qual_conv.json()["error"]["code"] == "qualitative_unit_conversion_forbidden"


def test_catalogue_rbac_and_tenant_isolated_reference_intervals(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    org_b = ocr_env["org_b"]
    doc_token = ocr_env["doctor_token"]
    other_doc_token = ocr_env["other_doc_token"]
    patient_token = ocr_env["patient_token"]
    viewer_token = ocr_env["viewer_token"]

    # Ensure categories/tests seeded cleanly.
    tests = client.get(
        "/api/v1/catalogue/tests",
        params={"q": "Creatinine"},
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()["items"]
    creat_id = tests[0]["id"]

    # Patients & VIEWER cannot create canonical tests, add aliases, or manage intervals.
    for denied_token in (patient_token, viewer_token):
        assert (
            client.post(
                "/api/v1/catalogue/tests",
                headers={"Authorization": f"Bearer {denied_token}"},
                json={
                    "code": "CUSTOM_DENY",
                    "name": "Unauthorized Test",
                    "category": "Other",
                    "standard_unit": "mg/dL",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/catalogue/tests/{creat_id}/aliases",
                headers={"Authorization": f"Bearer {denied_token}"},
                json={"alias_name": "Unauthorized Alias"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/catalogue/reference-intervals",
                headers={
                    "Authorization": f"Bearer {denied_token}",
                    "X-Organization-Id": str(org_a.id),
                },
                json={
                    "parameter_id": creat_id,
                    "laboratory_name": "Forbidden Lab",
                    "unit": "mg/dL",
                    "reference_low": 0.6,
                    "reference_high": 1.2,
                },
            ).status_code
            == 403
        )

    # Doctor in Org A creates a canonical test, alias, and Org A laboratory reference interval.
    new_test = client.post(
        "/api/v1/catalogue/tests",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={
            "code": "FERRITIN",
            "name": "Serum Ferritin",
            "category": "Complete Blood Count (CBC)",
            "category_slug": "cbc",
            "standard_unit": "ng/mL",
        },
    )
    assert new_test.status_code == 201
    ferritin_id = new_test.json()["id"]

    alias_resp = client.post(
        f"/api/v1/catalogue/tests/{ferritin_id}/aliases",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={"alias_name": "Ferritin Level"},
    )
    assert alias_resp.status_code == 201

    iv_resp = client.post(
        "/api/v1/catalogue/reference-intervals",
        headers={"Authorization": f"Bearer {doc_token}", "X-Organization-Id": str(org_a.id)},
        json={
            "parameter_id": creat_id,
            "laboratory_name": "Org A Central Lab",
            "unit": "mg/dL",
            "sex_applicability": "female",
            "age_min_years": 18,
            "age_max_years": 65,
            "reference_low": 0.5,
            "reference_high": 1.1,
            "reference_text": "0.5 - 1.1",
            "source_note": "Org A Chemistry SOP v3",
        },
    )
    assert iv_resp.status_code == 201
    iv_id = iv_resp.json()["id"]
    assert iv_resp.json()["interval_type"] == "lab_reference_interval"

    # Org B doctor CANNOT list or update Org A's laboratory reference intervals!
    org_b_list = client.get(
        "/api/v1/catalogue/reference-intervals",
        headers={"Authorization": f"Bearer {other_doc_token}", "X-Organization-Id": str(org_b.id)},
    )
    assert org_b_list.status_code == 200
    assert org_b_list.json() == []

    cross_patch = client.patch(
        f"/api/v1/catalogue/reference-intervals/{iv_id}",
        headers={"Authorization": f"Bearer {other_doc_token}", "X-Organization-Id": str(org_b.id)},
        json={"is_active": False},
    )
    assert cross_patch.status_code == 403

    with SessionFactory() as db:
        actions = set(db.scalars(select(AuditLog.action)).all())
        assert "catalogue_test_created" in actions
        assert "catalogue_alias_created" in actions
        assert "lab_reference_interval_created" in actions
        assert "catalogue_access_denied" in actions


def test_ocr_mapping_review_conversion_provenance_and_historical_compatibility(
    ocr_env: dict,  # noqa: F811
) -> None:
    client: TestClient = ocr_env["client"]
    SessionFactory = ocr_env["session_factory"]
    org_a = ocr_env["org_a"]
    patient = ocr_env["patient"]
    doc_token = ocr_env["doctor_token"]

    # Include alias SGPT, FBS, SI Hemoglobin in g/L, qualitative Urine Protein, and Custom Marker.
    pdf_bytes = _make_text_pdf(
        [
            "SGPT: 42 U/L (7 - 56)",
            "FBS: 5.5 mmol/L (3.9 - 5.5)",
            "Hb: 135 g/L (130 - 170)",
            "Blood Sugar: 105 mg/dL",
            "Unknown Assay: Positive",
        ]
    )
    doc_id, _ = _upload_and_wait_ocr(
        client,
        org_id=org_a.id,
        patient_id=patient.id,
        token=doc_token,
        filename="alias_and_units.pdf",
        content=pdf_bytes,
        mime_type="application/pdf",
    )

    extracted = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    ).json()
    by_name = {i["test_name_original"]: i for i in extracted["items"]}

    # 1. Alias suggestions are non-binding immediately after OCR (mapped_parameter_id is None!).
    assert by_name["SGPT"]["mapping_status"] == "suggested"
    assert by_name["SGPT"]["suggested_parameter_code"] == "ALT"
    assert by_name["SGPT"]["mapped_parameter_id"] is None

    assert by_name["FBS"]["mapping_status"] == "suggested"
    assert by_name["FBS"]["suggested_parameter_code"] == "GLU_FASTING"
    assert by_name["FBS"]["unit_compatibility"]["conversion_available"] is True

    assert by_name["Blood Sugar"]["mapping_status"] == "needs_manual_review"
    assert by_name["Blood Sugar"]["suggested_parameter_id"] is None

    assert by_name["Unknown Assay"]["mapping_status"] == "unmapped"
    assert by_name["Unknown Assay"]["suggested_parameter_id"] is None

    # ORG_ADMIN cannot confirm or reject clinical candidate mappings!
    with SessionFactory() as db:
        admin_user, admin_token = _create_user_and_login(
            client,
            db,
            email="cat.orgadmin@example.org",
            full_name="Cat Org Admin",
            role=UserRole.DOCTOR,
        )
        db.add(
            OrganizationMembership(
                user_id=admin_user.id,
                organization_id=org_a.id,
                role=OrganizationRole.ORG_ADMIN,
                status=MembershipStatus.ACTIVE,
            )
        )
        db.commit()

    assert (
        client.post(
            f"/api/v1/extracted-results/{by_name['SGPT']['id']}/mapping",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"action": "confirm"},
        ).status_code
        == 403
    )

    # 2. Clinical doctor confirms FBS -> GLU_FASTING with explicit validated conversion to mg/dL.
    fbs_map = client.post(
        f"/api/v1/extracted-results/{by_name['FBS']['id']}/mapping",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"action": "confirm", "convert_to_standard_unit": True},
    )
    assert fbs_map.status_code == 200
    assert fbs_map.json()["mapping_status"] == "confirmed"
    assert fbs_map.json()["mapped_parameter_code"] == "GLU_FASTING"
    assert fbs_map.json()["convert_to_standard_unit"] is True

    # Approve FBS -> preserves original 5.5 mmol/L and stores 99.0858 mg/dL + provenance.
    fbs_app = client.post(
        f"/api/v1/extracted-results/{by_name['FBS']['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert fbs_app.status_code == 200
    fbs_res = fbs_app.json()["confirmed_result"]
    assert fbs_res["raw_parameter_name"] == "FBS"
    assert fbs_res["parameter_id"] == fbs_map.json()["mapped_parameter_id"]
    assert fbs_res["original_value_text"] == "5.5"
    assert Decimal(str(fbs_res["original_numeric_value"])) == Decimal("5.5")
    assert fbs_res["original_unit"] == "mmol/L"
    assert fbs_res["unit_conversion_applied"] is True
    assert Decimal(str(fbs_res["standardized_numeric_value"])) == Decimal("99.0858")
    assert fbs_res["standardized_unit"] == "mg/dL"
    assert fbs_res["conversion_provenance_json"]["from_unit"] == "mmol/L"

    # 3. Reject suggestion on SGPT -> stays mapped_parameter_id=None even after approval!
    sgpt_rej = client.post(
        f"/api/v1/extracted-results/{by_name['SGPT']['id']}/mapping",
        headers={"Authorization": f"Bearer {doc_token}"},
        json={"action": "reject"},
    )
    assert sgpt_rej.status_code == 200
    assert sgpt_rej.json()["mapping_status"] == "rejected"

    sgpt_app = client.post(
        f"/api/v1/extracted-results/{by_name['SGPT']['id']}/approve",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert sgpt_app.status_code == 200
    assert sgpt_app.json()["confirmed_result"]["parameter_id"] is None
    assert sgpt_app.json()["confirmed_result"]["raw_parameter_name"] == "SGPT"

    # 4. Historical unmapped result without provenance/mapping remains accessible cleanly.
    with SessionFactory() as db:
        legacy_report = LaboratoryReport(
            patient_id=patient.id,
            organization_id=org_a.id,
            document_id=uuid.UUID(doc_id),
            lab_name="Legacy Report",
            report_code="LEGACY-01",
        )
        db.add(legacy_report)
        db.flush()
        db.add(
            TestResult(
                report_id=legacy_report.id,
                parameter_id=None,
                raw_parameter_name="Historical Unmapped Marker",
                numeric_value=Decimal("12.34"),
                unit="U/L",
                is_verified=True,
            )
        )
        db.commit()

    refreshed_list = client.get(
        f"/api/v1/documents/{doc_id}/extracted-results",
        headers={"Authorization": f"Bearer {doc_token}"},
    )
    assert refreshed_list.status_code == 200
    raw_names = {r["raw_parameter_name"] for r in refreshed_list.json()["confirmed_results"]}
    assert {"FBS", "SGPT", "Historical Unmapped Marker"}.issubset(raw_names)
