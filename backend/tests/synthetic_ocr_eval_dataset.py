"""Synthetic multi-category OCR evaluation dataset and deterministic parser scorer.

Evaluation Scope & Explicit Limitations
---------------------------------------
1. **What this benchmark actually measures:**
   ``evaluate_parser_quality()`` feeds pre-constructed, clean synthetic text strings
   (``PageTextResult``) directly into ``parse_lab_candidates_from_pages()``. Therefore it measures
   only **deterministic parser extraction performance on synthetic layouts**.
2. **How that differs from other accuracy/confidence metrics:**
   - **OCR Engine Confidence (``ocr_confidence``):** Word-level mean confidence emitted by
     Tesseract on rasterized pages; reflects glyph recognition certainty, not medical truth.
   - **Parser Heuristic Confidence (``parser_confidence``):** Rule-based structural completeness
     score assigned by ``lab_parser``; not a calibrated statistical probability.
   - **End-to-End OCR Extraction Accuracy:** Measures the combined PDF/image -> PyMuPDF/Pillow/
     Tesseract -> parser pipeline on rendered or scanned documents (separately tested with real
     Tesseract raster images, not by this string-only dataset).
   - **Real-World Clinical Accuracy:** Unmeasured in LabSense today. High scores on this
     synthetic parser suite do **not** validate clinical accuracy or real hospital scan performance.
3. **Requirements for future real-world validation:**
   Before clinical deployment, evaluate end-to-end extraction against an IRB/ethics-approved,
   properly de-identified real-world multi-institution dataset capturing:
   - Skewed, low-DPI, photographed, stamped, multi-column, and multi-page laboratory reports;
   - Double-annotated clinician ground truth with Character/Word Error Rate (CER/WER);
   - Per-field precision, recall, F1, false-negative analyte omission rate with confidence
     intervals, and empirical calibration curves for ``ocr_confidence``.
"""

from dataclasses import dataclass
from decimal import Decimal

from app.core.lab_parser import parse_lab_candidates_from_pages
from app.core.ocr_engine import PageTextResult


@dataclass(frozen=True)
class ExpectedEntry:
    """Ground-truth expectation for one synthetic laboratory report entry."""

    test_name: str
    result_value: str
    unit: str | None
    reference_range: str | None


@dataclass(frozen=True)
class EvalCase:
    """One synthetic laboratory report fixture covering layout and value variations."""

    case_id: str
    category: str
    method: str
    ocr_confidence: Decimal | None
    raw_text: str
    expected: tuple[ExpectedEntry, ...]


SYNTHETIC_EVAL_DATASET: tuple[EvalCase, ...] = (
    EvalCase(
        case_id="cbc_standard",
        category="CBC Report",
        method="embedded_text",
        ocr_confidence=None,
        raw_text=(
            "Specimen: Whole Blood\n"
            "Collection Date: 2026-12-01\n"
            "Hemoglobin: 13.5 g/dL\n"
            "Reference Range: 13.0 - 17.0\n"
            "WBC Count: 7,500 cells/cumm\n"
            "Reference Range: 4,000 - 11,000\n"
            "Platelet Count: 250,000 /cumm\n"
            "Reference Range: 150,000 - 450,000\n"
        ),
        expected=(
            ExpectedEntry("Hemoglobin", "13.5", "g/dL", "13.0 - 17.0"),
            ExpectedEntry("WBC Count", "7,500", "cells/cumm", "4,000 - 11,000"),
            ExpectedEntry("Platelet Count", "250,000", "/cumm", "150,000 - 450,000"),
        ),
    ),
    EvalCase(
        case_id="blood_glucose",
        category="Blood Glucose Report",
        method="ocr",
        ocr_confidence=Decimal("0.9100"),
        raw_text=(
            "Specimen: Plasma\n"
            "Fasting Glucose: 112 mg/dL (70–100) HIGH\n"
            "HbA1c: 6.4 % Ref: 4.0 to 5.6\n"
            "Postprandial Glucose: 154 mg/dL Ref: < 140 HIGH\n"
        ),
        expected=(
            ExpectedEntry("Fasting Glucose", "112", "mg/dL", "70–100"),
            ExpectedEntry("HbA1c", "6.4", "%", "4.0 to 5.6"),
            ExpectedEntry("Postprandial Glucose", "154", "mg/dL", "< 140"),
        ),
    ),
    EvalCase(
        case_id="lipid_profile",
        category="Lipid Profile",
        method="embedded_text",
        ocr_confidence=None,
        raw_text=(
            "Specimen: Serum\n"
            "Total Cholesterol   218   mg/dL   < 200   H\n"
            "LDL Cholesterol   138   mg/dL   < 100   H\n"
            "HDL Cholesterol   48   mg/dL   >= 40\n"
            "Triglycerides   162   mg/dL   < 150   H\n"
        ),
        expected=(
            ExpectedEntry("Total Cholesterol", "218", "mg/dL", "< 200"),
            ExpectedEntry("LDL Cholesterol", "138", "mg/dL", "< 100"),
            ExpectedEntry("HDL Cholesterol", "48", "mg/dL", ">= 40"),
            ExpectedEntry("Triglycerides", "162", "mg/dL", "< 150"),
        ),
    ),
    EvalCase(
        case_id="liver_function",
        category="Liver Function Tests",
        method="embedded_text",
        ocr_confidence=None,
        raw_text=(
            "ALT (SGPT) | 56 | U/L | 7 - 55 | HIGH\n"
            "AST (SGOT) | 38 | U/L | 8 - 48\n"
            "Total Bilirubin | 0.9 | mg/dL | 0.1 - 1.2\n"
            "Alkaline Phosphatase | 92 | U/L | 44 - 147\n"
        ),
        expected=(
            ExpectedEntry("ALT (SGPT)", "56", "U/L", "7 - 55"),
            ExpectedEntry("AST (SGOT)", "38", "U/L", "8 - 48"),
            ExpectedEntry("Total Bilirubin", "0.9", "mg/dL", "0.1 - 1.2"),
            ExpectedEntry("Alkaline Phosphatase", "92", "U/L", "44 - 147"),
        ),
    ),
    EvalCase(
        case_id="kidney_function",
        category="Kidney Function Tests",
        method="ocr",
        ocr_confidence=Decimal("0.8800"),
        raw_text=(
            "Serum Creatinine: 1.1 mg/dL (0.6 - 1.3)\n"
            "BUN: 16 mg/dL Ref: 7 - 20\n"
            "eGFR: > 60 mL/min/1.73m2\n"
        ),
        expected=(
            ExpectedEntry("Serum Creatinine", "1.1", "mg/dL", "0.6 - 1.3"),
            ExpectedEntry("BUN", "16", "mg/dL", "7 - 20"),
            ExpectedEntry("eGFR", "> 60", "mL/min/1.73m2", None),
        ),
    ),
    EvalCase(
        case_id="urine_and_qualitative",
        category="Urine & Qualitative Results",
        method="embedded_text",
        ocr_confidence=None,
        raw_text=(
            "Specimen: Urine\n"
            "Specific Gravity: 1.018\n"
            "Urine pH: 6.0 (4.5 - 8.0)\n"
            "Urine Protein: Trace\n"
            "Urine Glucose: Negative\n"
            "Urine Ketones: Positive\n"
            "HBsAg: Non-Reactive\n"
        ),
        expected=(
            ExpectedEntry("Specific Gravity", "1.018", None, None),
            ExpectedEntry("Urine pH", "6.0", None, "4.5 - 8.0"),
            ExpectedEntry("Urine Protein", "Trace", None, None),
            ExpectedEntry("Urine Glucose", "Negative", None, None),
            ExpectedEntry("Urine Ketones", "Positive", None, None),
            ExpectedEntry("HBsAg", "Non-Reactive", None, None),
        ),
    ),
    EvalCase(
        case_id="missing_units_and_poor_table",
        category="Missing Units & Poorly Formatted OCR Table",
        method="ocr",
        ocr_confidence=Decimal("0.6800"),
        raw_text=(
            "Patient Name: Synthetic Demo\n"
            "Invoice: 88219\n"
            "WBC Count: 7200\n"
            "RBC Count\t4.6\t10^6/uL\t4.2 - 5.9\n"
            "Creatinine: 1.8 HIGH noisy comment\n"
            "INR: 1.1\n"
        ),
        expected=(
            ExpectedEntry("WBC Count", "7200", None, None),
            ExpectedEntry("RBC Count", "4.6", "10^6/uL", "4.2 - 5.9"),
            ExpectedEntry("Creatinine", "1.8", None, None),
            ExpectedEntry("INR", "1.1", None, None),
        ),
    ),
)


def evaluate_parser_quality() -> dict[str, object]:
    """Run deterministic parser over SYNTHETIC_EVAL_DATASET and return exact metrics."""
    total_expected = 0
    total_extracted = 0
    matched_name = 0
    matched_value = 0
    expected_units = 0
    matched_units = 0
    expected_refs = 0
    matched_refs = 0
    per_case: list[dict[str, object]] = []

    for case in SYNTHETIC_EVAL_DATASET:
        parsed = parse_lab_candidates_from_pages(
            [
                PageTextResult(
                    page_number=1,
                    method=case.method,
                    text=case.raw_text,
                    ocr_confidence=case.ocr_confidence,
                )
            ]
        )
        total_extracted += len(parsed)
        by_name = {c.test_name_original.strip().lower(): c for c in parsed}

        case_names = 0
        case_vals = 0
        for exp in case.expected:
            total_expected += 1
            if exp.unit is not None:
                expected_units += 1
            if exp.reference_range is not None:
                expected_refs += 1

            found = by_name.get(exp.test_name.strip().lower())
            if found is not None:
                matched_name += 1
                case_names += 1
                if found.result_value_original.strip() == exp.result_value.strip():
                    matched_value += 1
                    case_vals += 1
                if exp.unit is not None and found.unit_original == exp.unit:
                    matched_units += 1
                if (
                    exp.reference_range is not None
                    and found.reference_range_original == exp.reference_range
                ):
                    matched_refs += 1

        per_case.append(
            {
                "case_id": case.case_id,
                "category": case.category,
                "expected": len(case.expected),
                "extracted": len(parsed),
                "matched_names": case_names,
                "matched_values": case_vals,
            }
        )

    return {
        "total_expected": total_expected,
        "total_extracted": total_extracted,
        "test_name_matched": matched_name,
        "test_name_accuracy": round(matched_name / max(total_expected, 1), 4),
        "result_value_matched": matched_value,
        "result_value_accuracy": round(matched_value / max(total_expected, 1), 4),
        "unit_expected": expected_units,
        "unit_matched": matched_units,
        "unit_accuracy": round(matched_units / max(expected_units, 1), 4),
        "reference_range_expected": expected_refs,
        "reference_range_matched": matched_refs,
        "reference_range_accuracy": round(matched_refs / max(expected_refs, 1), 4),
        "per_case": per_case,
    }
