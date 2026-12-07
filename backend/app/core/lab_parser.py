"""Deterministic rule-based laboratory report candidate parser (no LLM, no auto-diagnosis).

Confidence Semantics:
- ``ocr_confidence``: Word-level Tesseract OCR engine confidence in ``[0, 1]`` (``None`` for
  embedded-text PDF pages where OCR did not run).
- ``parser_confidence``: Heuristic rule-based structural match confidence reflecting formatting
  completeness (test label, value, unit, reference range, absence of ambiguous tokens). It is
  **not** a medically validated probability.
- ``extraction_confidence``: Conservative review score bounded by ``min(ocr_confidence,
  parser_confidence)`` when OCR ran so weak OCR recognition is never masked by clean syntax.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.core.ocr_engine import PageTextResult

QUALITATIVE_VALUES: dict[str, str] = {
    "positive": "Positive",
    "negative": "Negative",
    "trace": "Trace",
    "reactive": "Reactive",
    "non-reactive": "Non-Reactive",
    "non reactive": "Non-Reactive",
    "detected": "Detected",
    "not detected": "Not Detected",
    "present": "Present",
    "absent": "Absent",
    "nil": "Nil",
    "none": "None",
    "normal": "Normal",
    "abnormal": "Abnormal",
    "equivocal": "Equivocal",
    "borderline": "Borderline",
    "cloudy": "Cloudy",
    "clear": "Clear",
    "yellow": "Yellow",
    "pale yellow": "Pale Yellow",
    "amber": "Amber",
}

# Dimensionless clinical tests legitimately reported without units even when ref range is absent.
DIMENSIONLESS_ALLOWLIST = frozenset({"specific gravity", "urine ph", "ph", "inr"})

# Conservative label-presence check; does NOT alter or overwrite test_name_original.
KNOWN_TEST_LABELS = frozenset(
    {
        "hemoglobin",
        "haemoglobin",
        "hb",
        "hgb",
        "wbc count",
        "wbc",
        "rbc count",
        "rbc",
        "platelet count",
        "platelets",
        "hematocrit",
        "pcv",
        "mcv",
        "mch",
        "mchc",
        "fasting glucose",
        "postprandial glucose",
        "random glucose",
        "hba1c",
        "total cholesterol",
        "ldl cholesterol",
        "hdl cholesterol",
        "triglycerides",
        "vldl cholesterol",
        "alt",
        "alt (sgpt)",
        "ast",
        "ast (sgot)",
        "total bilirubin",
        "direct bilirubin",
        "alkaline phosphatase",
        "creatinine",
        "serum creatinine",
        "bun",
        "blood urea nitrogen",
        "urea",
        "egfr",
        "uric acid",
        "sodium",
        "potassium",
        "chloride",
        "urine ph",
        "specific gravity",
        "urine protein",
        "urine glucose",
        "urine ketones",
        "inr",
    }
)

_IGNORED_KEY_PREFIXES = (
    "patient",
    "name",
    "age",
    "sex",
    "gender",
    "dob",
    "date of birth",
    "mrn",
    "uhid",
    "id",
    "lab id",
    "sample id",
    "report id",
    "phone",
    "mobile",
    "tel",
    "fax",
    "email",
    "address",
    "pin",
    "zip",
    "invoice",
    "bill",
    "receipt",
    "page",
    "printed",
    "reported",
    "approved by",
    "checked by",
    "verified by",
    "doctor",
    "referred by",
    "ref. by",
    "clinic",
    "hospital",
    "department",
    "method",
    "instrument",
    "comment",
    "note",
    "interpretation",
)

_SPECIMEN_RE = re.compile(
    r"^\s*(?:specimen|sample\s*type|sample)\s*[:\-]\s*(?P<val>[A-Za-z][A-Za-z0-9 /\-]{1,60})\s*$",
    re.IGNORECASE,
)
_COLLECTION_DATE_RE = re.compile(
    r"^\s*(?:collection\s*date|collected(?:\s*on|\s*at)?|sample\s*date)\s*[:\-]\s*(?P<val>.+?)\s*$",
    re.IGNORECASE,
)
_FOLLOWUP_REF_RE = re.compile(
    r"^\s*(?:reference\s*(?:range|interval)|ref\.?\s*range|normal\s*range|"
    r"biological\s*ref(?:erence)?\.?\s*(?:range|interval)?)\s*[:\-]\s*(?P<range>.+?)\s*$",
    re.IGNORECASE,
)
_FLAG_TOKEN_RE = re.compile(
    r"^(?:H|L|HIGH|LOW|CRIT|CRITICAL|ABNORMAL|\*+|!+)$",
    re.IGNORECASE,
)

# Inline colon/dash separator, or tabular multi-space / pipe / tab layout.
_COLON_LINE_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z][A-Za-z0-9 \-\(\)/.,%]{1,80}?)\s*[:\-]\s*(?P<rest>.+?)\s*$"
)
_TABULAR_LINE_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z][A-Za-z0-9 \-\(\)/.,%]{1,80}?)"
    r"(?:\s{2,}|\t+|\s*\|\s*)"
    r"(?P<rest>.+?)\s*$"
)

_NUMERIC_VALUE_AND_REST_RE = re.compile(
    r"^(?P<val>[<>≤≥]?\s*\d{1,3}(?:,\d{3})*(?:\.\d+)?|[<>≤≥]?\s*\d+(?:\.\d+)?)"
    r"(?:\s+(?P<tail>.+))?$"
)
_INLINE_REF_RE = re.compile(
    r"(?:\(?\s*(?:ref(?:erence)?\.?\s*(?:range|interval)?\s*[:\-]?\s*)?"
    r"(?P<range>(?:\d+(?:,\d{3})*(?:\.\d+)?\s*[-–to]+\s*\d+(?:,\d{3})*(?:\.\d+)?)"
    r"|(?:[<>≤≥]=?\s*\d+(?:,\d{3})*(?:\.\d+)?))\s*\)?)",
    re.IGNORECASE,
)
_UNIT_TOKEN_RE = re.compile(
    r"^(?:[A-Za-z/%µμ][A-Za-z0-9/^%µμ.\-]*|10\^[0-9]+/[A-Za-z]+|x10\^[0-9]+/[A-Za-z]+)$"
)


@dataclass(frozen=True)
class ParsedLabCandidate:
    """Structured candidate extracted deterministically prior to human verification."""

    test_name_original: str
    normalized_test_name: str | None
    result_value_original: str
    is_numeric: bool
    numeric_value: Decimal | None
    unit_original: str | None
    reference_range_original: str | None
    printed_flag: str | None
    specimen: str | None
    collection_date: str | None
    page_number: int
    source_text: str
    ocr_confidence: Decimal | None
    parser_confidence: Decimal
    extraction_confidence: Decimal
    needs_review: bool
    review_notes: str | None = None


def _is_ignored_label(label: str) -> bool:
    lowered = label.strip().lower()
    if len(lowered) < 2:
        return True
    for prefix in _IGNORED_KEY_PREFIXES:
        if (
            lowered == prefix
            or lowered.startswith(f"{prefix} ")
            or lowered.startswith(f"{prefix}.")
        ):
            return True
    if re.fullmatch(r"[\d/.\-: ]+", lowered):
        return True
    return False


def _parse_numeric_decimal(raw_val: str) -> Decimal | None:
    cleaned = raw_val.strip().lstrip("<>≤≥=").strip().replace(",", "")
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _split_unit_ref_and_flag(tail: str | None) -> tuple[str | None, str | None, str | None, bool]:
    """Extract unit, optional printed reference range, optional flag, and ambiguity signal."""
    if not tail:
        return None, None, None, False

    # Normalize multi-column pipe/tab delimiters inside value tail into single spaces.
    remaining = re.sub(r"\s*(?:\||\t)+\s*", " ", tail.strip())
    remaining = re.sub(r"\s+", " ", remaining).strip()

    printed_flag: str | None = None
    ref_range: str | None = None
    ambiguous = False

    tokens = remaining.split()
    kept_tokens: list[str] = []
    for tok in tokens:
        stripped_tok = tok.strip("[]()")
        if _FLAG_TOKEN_RE.match(stripped_tok) and printed_flag is None:
            printed_flag = stripped_tok.upper()
        else:
            kept_tokens.append(tok)
    remaining = " ".join(kept_tokens).strip()

    # Extract embedded reference range if present.
    ref_match = _INLINE_REF_RE.search(remaining)
    if ref_match:
        ref_range = re.sub(r"\s+", " ", ref_match.group("range").strip())
        before = remaining[: ref_match.start()].strip(" |-")
        after = remaining[ref_match.end() :].strip(" |-")
        if after:
            if _FLAG_TOKEN_RE.match(after.strip("[]()")) and not printed_flag:
                printed_flag = after.strip("[]()").upper()
            else:
                ambiguous = True
        remaining = before

    unit: str | None = None
    if remaining:
        unit_tokens = remaining.split()
        candidate_unit = unit_tokens[0].strip(",;")
        if len(unit_tokens) == 1 and _UNIT_TOKEN_RE.match(candidate_unit):
            unit = candidate_unit[:64]
        else:
            ambiguous = True

    return unit, ref_range, printed_flag, ambiguous


def _combine_scores_and_flags(
    *,
    ocr_confidence: Decimal | None,
    parser_confidence: Decimal,
    is_numeric: bool,
    unit: str | None,
    ambiguous: bool,
    printed_flag: str | None,
    has_inequality: bool,
    is_dimensionless_known: bool,
) -> tuple[Decimal, bool, str | None]:
    reasons: list[str] = []
    overall = parser_confidence
    if ocr_confidence is not None and ocr_confidence < overall:
        overall = ocr_confidence
    overall = max(Decimal("0.1000"), min(Decimal("0.9800"), overall))

    if ocr_confidence is not None and ocr_confidence < Decimal("0.7500"):
        reasons.append("low_ocr_confidence")
    if parser_confidence < Decimal("0.7800"):
        reasons.append("low_parser_confidence")
    if is_numeric and unit is None and not is_dimensionless_known:
        reasons.append("missing_unit")
    if ambiguous:
        reasons.append("ambiguous_formatting")
    if printed_flag is not None:
        reasons.append("printed_flag_present")
    if has_inequality:
        reasons.append("inequality_qualifier")

    needs_review = bool(reasons) or overall < Decimal("0.7800")
    return overall, needs_review, ", ".join(reasons) if reasons else None


def _parse_value_segment(
    *,
    test_name: str,
    rest: str,
    specimen: str | None,
    collection_date: str | None,
    page_number: int,
    source_text: str,
    page_method: str,
    ocr_confidence: Decimal | None,
) -> ParsedLabCandidate | None:
    cleaned_rest = re.sub(r"\s+", " ", rest.strip())
    if not cleaned_rest:
        return None

    lowered_rest = cleaned_rest.lower()
    lowered_name = test_name.strip().lower()
    is_dimensionless_known = lowered_name in DIMENSIONLESS_ALLOWLIST
    is_known_label = lowered_name in KNOWN_TEST_LABELS

    # 1. Qualitative values (e.g., Positive, Negative, Trace, Non-Reactive).
    for token, canonical_qual in QUALITATIVE_VALUES.items():
        if re.match(rf"^{re.escape(token)}(?:\b|$)", lowered_rest):
            after = cleaned_rest[len(token) :].strip(" |-")
            unit, ref_range, printed_flag, ambiguous = _split_unit_ref_and_flag(after)
            parser_conf = Decimal("0.9000") if page_method == "embedded_text" else Decimal("0.8400")
            if ref_range is not None:
                parser_conf += Decimal("0.0400")
            if ambiguous:
                parser_conf -= Decimal("0.1800")
            overall, needs_review, review_notes = _combine_scores_and_flags(
                ocr_confidence=ocr_confidence,
                parser_confidence=parser_conf,
                is_numeric=False,
                unit=unit,
                ambiguous=ambiguous,
                printed_flag=printed_flag,
                has_inequality=False,
                is_dimensionless_known=True,
            )
            return ParsedLabCandidate(
                test_name_original=test_name[:200],
                normalized_test_name=None,  # Never invent normalized test names.
                result_value_original=canonical_qual,
                is_numeric=False,
                numeric_value=None,
                unit_original=unit,
                reference_range_original=ref_range,
                printed_flag=printed_flag,
                specimen=specimen,
                collection_date=collection_date,
                page_number=page_number,
                source_text=source_text,
                ocr_confidence=ocr_confidence,
                parser_confidence=parser_conf,
                extraction_confidence=overall,
                needs_review=needs_review,
                review_notes=review_notes,
            )

    # 2. Numeric result value (reject date/time patterns first).
    if re.match(r"^\d{1,4}[/\-]\d{1,2}[/\-]\d{1,4}(?:\b|$)", cleaned_rest):
        return None
    num_match = _NUMERIC_VALUE_AND_REST_RE.match(cleaned_rest)
    if not num_match:
        return None

    raw_val = re.sub(r"\s+", " ", num_match.group("val").strip())
    tail = num_match.group("tail")
    numeric_dec = _parse_numeric_decimal(raw_val)
    if numeric_dec is None:
        return None

    unit, ref_range, printed_flag, ambiguous = _split_unit_ref_and_flag(tail)

    # Skip arbitrary numeric key-value lines unless unit, ref_range, flag, or known analyte exists.
    if unit is None and ref_range is None and printed_flag is None and not is_known_label:
        return None

    parser_conf = Decimal("0.8600") if page_method == "embedded_text" else Decimal("0.8100")
    if unit is not None:
        parser_conf += Decimal("0.0400")
    if ref_range is not None:
        parser_conf += Decimal("0.0500")
    if unit is None and not is_dimensionless_known:
        parser_conf -= Decimal("0.1400")
    if ambiguous:
        parser_conf -= Decimal("0.1600")
    has_inequality = raw_val.startswith(("<", ">", "≤", "≥"))
    if has_inequality:
        parser_conf -= Decimal("0.0500")

    overall, needs_review, review_notes = _combine_scores_and_flags(
        ocr_confidence=ocr_confidence,
        parser_confidence=parser_conf,
        is_numeric=True,
        unit=unit,
        ambiguous=ambiguous,
        printed_flag=printed_flag,
        has_inequality=has_inequality,
        is_dimensionless_known=is_dimensionless_known,
    )

    return ParsedLabCandidate(
        test_name_original=test_name[:200],
        normalized_test_name=None,  # Never invent normalized test names.
        result_value_original=raw_val[:200],
        is_numeric=True,
        numeric_value=numeric_dec,
        unit_original=unit,
        reference_range_original=ref_range,
        printed_flag=printed_flag,
        specimen=specimen,
        collection_date=collection_date,
        page_number=page_number,
        source_text=source_text,
        ocr_confidence=ocr_confidence,
        parser_confidence=max(Decimal("0.1000"), min(Decimal("0.9800"), parser_conf)),
        extraction_confidence=overall,
        needs_review=needs_review,
        review_notes=review_notes,
    )


def parse_lab_candidates_from_pages(pages: list[PageTextResult]) -> list[ParsedLabCandidate]:
    """Deterministically parse candidate laboratory entries across extracted document pages."""
    candidates: list[ParsedLabCandidate] = []
    current_specimen: str | None = None
    current_collection_date: str | None = None

    for page in pages:
        lines = page.text.splitlines()
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue

            specimen_match = _SPECIMEN_RE.match(line)
            if specimen_match:
                current_specimen = specimen_match.group("val").strip()[:80]
                continue

            date_match = _COLLECTION_DATE_RE.match(line)
            if date_match:
                current_collection_date = date_match.group("val").strip()[:64]
                continue

            ref_followup = _FOLLOWUP_REF_RE.match(line)
            if ref_followup and candidates and candidates[-1].page_number == page.page_number:
                prev = candidates[-1]
                if prev.reference_range_original is None:
                    new_parser_conf = min(
                        Decimal("0.9600"), prev.parser_confidence + Decimal("0.0500")
                    )
                    new_overall = (
                        min(prev.ocr_confidence, new_parser_conf)
                        if prev.ocr_confidence is not None
                        else new_parser_conf
                    )
                    is_dim = prev.test_name_original.strip().lower() in DIMENSIONLESS_ALLOWLIST
                    new_overall, new_needs_review, new_notes = _combine_scores_and_flags(
                        ocr_confidence=prev.ocr_confidence,
                        parser_confidence=new_parser_conf,
                        is_numeric=prev.is_numeric,
                        unit=prev.unit_original,
                        ambiguous="ambiguous_formatting" in (prev.review_notes or ""),
                        printed_flag=prev.printed_flag,
                        has_inequality=prev.result_value_original.startswith(("<", ">", "≤", "≥")),
                        is_dimensionless_known=is_dim,
                    )
                    candidates[-1] = ParsedLabCandidate(
                        test_name_original=prev.test_name_original,
                        normalized_test_name=prev.normalized_test_name,
                        result_value_original=prev.result_value_original,
                        is_numeric=prev.is_numeric,
                        numeric_value=prev.numeric_value,
                        unit_original=prev.unit_original,
                        reference_range_original=ref_followup.group("range").strip()[:160],
                        printed_flag=prev.printed_flag,
                        specimen=prev.specimen,
                        collection_date=prev.collection_date,
                        page_number=prev.page_number,
                        source_text=f"{prev.source_text}\n{line}",
                        ocr_confidence=prev.ocr_confidence,
                        parser_confidence=new_parser_conf,
                        extraction_confidence=new_overall,
                        needs_review=new_needs_review,
                        review_notes=new_notes,
                    )
                continue

            matched = _COLON_LINE_RE.match(line) or _TABULAR_LINE_RE.match(line)
            if not matched:
                continue

            test_name = re.sub(r"\s+", " ", matched.group("name").strip())
            if _is_ignored_label(test_name):
                continue

            parsed = _parse_value_segment(
                test_name=test_name,
                rest=matched.group("rest"),
                specimen=current_specimen,
                collection_date=current_collection_date,
                page_number=page.page_number,
                source_text=line,
                page_method=page.method,
                ocr_confidence=page.ocr_confidence,
            )
            if parsed is not None:
                candidates.append(parsed)

    return candidates
