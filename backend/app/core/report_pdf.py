"""Safe programmatic PyMuPDF generator for verified longitudinal laboratory PDF reports."""

import textwrap
from datetime import date, datetime
from typing import Any

import pymupdf

from app.schemas.ai_summary import AiSummaryResponse
from app.schemas.analytics import (
    BiomarkerMeasurementPointResponse,
    PatientAnalyticsOverviewResponse,
)

# A4 dimensions in PostScript points (1 pt = 1/72 inch)
PAGE_WIDTH = 595.0
PAGE_HEIGHT = 842.0
MARGIN_X = 40.0
TOP_MARGIN = 44.0
BOTTOM_MARGIN = 52.0
CONTENT_WIDTH = PAGE_WIDTH - (2 * MARGIN_X)

COLOR_NAVY = (0.06, 0.14, 0.24)
COLOR_TEAL = (0.06, 0.46, 0.43)
COLOR_SLATE = (0.35, 0.42, 0.50)
COLOR_DARK = (0.12, 0.16, 0.22)
COLOR_LIGHT_BG = (0.95, 0.97, 0.98)
COLOR_WARN_BG = (1.0, 0.97, 0.92)
COLOR_WARN_BORDER = (0.85, 0.52, 0.08)
COLOR_BORDER = (0.84, 0.88, 0.92)
COLOR_WHITE = (1.0, 1.0, 1.0)


def sanitize_pdf_text(raw: object) -> str:
    """Strip control characters and normalize glyphs into deterministic Helvetica-safe text."""
    if raw is None:
        return ""
    text = str(raw)
    replacements = {
        "\u2014": "-",
        "\u2013": "-",
        "\u2192": "->",
        "\u2265": ">=",
        "\u2264": "<=",
        "\u00d7": "*",
        "\u2022": "-",
        "\r": " ",
        "\n": " ",
        "\t": " ",
    }
    for src, dst in replacements.items():
        text = text.replace(src, dst)
    cleaned_chars: list[str] = []
    for ch in text:
        code = ord(ch)
        if code < 32 or code == 127:
            continue
        # Keep printable ASCII and Latin-1 (preserves µ \xb5, ² \xb2, etc.).
        if code <= 255:
            cleaned_chars.append(ch)
        else:
            cleaned_chars.append("?")
    return " ".join("".join(cleaned_chars).split())


def _wrap_lines(text: str, width_chars: int) -> list[str]:
    clean = sanitize_pdf_text(text)
    if not clean:
        return ["-"]
    return textwrap.wrap(
        clean,
        width=max(width_chars, 12),
        break_long_words=True,
        break_on_hyphens=True,
    ) or ["-"]


class _ReportPdfCanvas:
    """Multi-page structured layout helper with page-break pagination and safe footers."""

    def __init__(self, *, report_identifier: str, title: str, generated_at: datetime) -> None:
        self.doc = pymupdf.open()
        self.report_identifier = sanitize_pdf_text(report_identifier)
        self.title = sanitize_pdf_text(title)
        self.generated_at = generated_at
        self.page: pymupdf.Page = self.doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        self.y = TOP_MARGIN

    def ensure_space(self, needed_height: float, continuation_label: str | None = None) -> None:
        if self.y + needed_height <= PAGE_HEIGHT - BOTTOM_MARGIN:
            return
        self.page = self.doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        self.y = TOP_MARGIN
        header_line = f"{self.title}  |  ID: {self.report_identifier}"
        if continuation_label:
            header_line = f"{header_line}  ({sanitize_pdf_text(continuation_label)})"
        self.page.insert_text(
            (MARGIN_X, self.y),
            header_line[:110],
            fontname="helv",
            fontsize=8,
            color=COLOR_SLATE,
        )
        self.y += 10
        self.page.draw_line(
            (MARGIN_X, self.y),
            (PAGE_WIDTH - MARGIN_X, self.y),
            color=COLOR_BORDER,
            width=0.6,
        )
        self.y += 14

    def draw_section_heading(self, heading: str) -> None:
        self.ensure_space(28)
        self.page.insert_text(
            (MARGIN_X, self.y + 10),
            sanitize_pdf_text(heading),
            fontname="hebo",
            fontsize=11,
            color=COLOR_NAVY,
        )
        self.y += 15
        self.page.draw_line(
            (MARGIN_X, self.y),
            (PAGE_WIDTH - MARGIN_X, self.y),
            color=COLOR_TEAL,
            width=1.2,
        )
        self.y += 10

    def draw_paragraph(
        self,
        text: str,
        *,
        fontsize: float = 8.5,
        color: tuple[float, float, float] = COLOR_DARK,
        bold: bool = False,
        indent: float = 0.0,
    ) -> None:
        max_chars = int((CONTENT_WIDTH - indent) / (fontsize * 0.52))
        lines = _wrap_lines(text, max_chars)
        line_h = fontsize + 3.5
        self.ensure_space(len(lines) * line_h + 4)
        font = "hebo" if bold else "helv"
        for line in lines:
            self.page.insert_text(
                (MARGIN_X + indent, self.y + fontsize),
                line,
                fontname=font,
                fontsize=fontsize,
                color=color,
            )
            self.y += line_h
        self.y += 3

    def draw_callout_box(
        self,
        title: str,
        body: str,
        *,
        bg_color: tuple[float, float, float] = COLOR_LIGHT_BG,
        border_color: tuple[float, float, float] = COLOR_TEAL,
        title_color: tuple[float, float, float] = COLOR_NAVY,
    ) -> None:
        lines = _wrap_lines(body, 92)
        box_h = 22 + len(lines) * 11.5 + 8
        self.ensure_space(box_h + 6)
        rect = pymupdf.Rect(MARGIN_X, self.y, PAGE_WIDTH - MARGIN_X, self.y + box_h)
        self.page.draw_rect(rect, color=border_color, fill=bg_color, width=0.8)
        self.page.insert_text(
            (MARGIN_X + 8, self.y + 13),
            sanitize_pdf_text(title),
            fontname="hebo",
            fontsize=9,
            color=title_color,
        )
        cy = self.y + 26
        for line in lines:
            self.page.insert_text(
                (MARGIN_X + 8, cy),
                line,
                fontname="helv",
                fontsize=8.2,
                color=COLOR_DARK,
            )
            cy += 11.5
        self.y += box_h + 8

    def draw_key_value_grid(self, pairs: list[tuple[str, str]]) -> None:
        col_w = CONTENT_WIDTH / 2.0
        rows = [pairs[i : i + 2] for i in range(0, len(pairs), 2)]
        row_h = 22.0
        self.ensure_space(len(rows) * row_h + 8)
        start_y = self.y
        total_h = len(rows) * row_h
        grid_rect = pymupdf.Rect(MARGIN_X, start_y, PAGE_WIDTH - MARGIN_X, start_y + total_h)
        self.page.draw_rect(grid_rect, color=COLOR_BORDER, fill=COLOR_LIGHT_BG, width=0.6)

        for r_idx, pair_row in enumerate(rows):
            ry = start_y + r_idx * row_h
            if r_idx > 0:
                self.page.draw_line(
                    (MARGIN_X, ry),
                    (PAGE_WIDTH - MARGIN_X, ry),
                    color=COLOR_BORDER,
                    width=0.4,
                )
            for c_idx, (label, val) in enumerate(pair_row):
                cx = MARGIN_X + c_idx * col_w + 8
                self.page.insert_text(
                    (cx, ry + 9),
                    sanitize_pdf_text(label).upper()[:42],
                    fontname="hebo",
                    fontsize=6.8,
                    color=COLOR_SLATE,
                )
                self.page.insert_text(
                    (cx, ry + 18.5),
                    sanitize_pdf_text(val)[:56] or "Not recorded",
                    fontname="helv",
                    fontsize=8.2,
                    color=COLOR_DARK,
                )
        self.y += total_h + 10

    def draw_table(
        self,
        headers: list[str],
        col_widths: list[float],
        rows: list[list[str]],
        *,
        section_label: str,
    ) -> None:
        header_h = 18.0

        def _render_header() -> None:
            hdr_rect = pymupdf.Rect(MARGIN_X, self.y, PAGE_WIDTH - MARGIN_X, self.y + header_h)
            self.page.draw_rect(hdr_rect, color=COLOR_NAVY, fill=COLOR_NAVY, width=0.5)
            cx = MARGIN_X + 4
            for h_text, w in zip(headers, col_widths, strict=True):
                self.page.insert_text(
                    (cx, self.y + 12.5),
                    sanitize_pdf_text(h_text)[: int(w / 4.2)],
                    fontname="hebo",
                    fontsize=7.5,
                    color=COLOR_WHITE,
                )
                cx += w
            self.y += header_h

        self.ensure_space(header_h + 24, continuation_label=section_label)
        _render_header()

        for row_idx, row_cells in enumerate(rows):
            wrapped_cols: list[list[str]] = []
            for cell_text, w in zip(row_cells, col_widths, strict=True):
                max_ch = max(int((w - 6) / 4.4), 4)
                wrapped_cols.append(_wrap_lines(cell_text, max_ch))
            max_lines = max(len(c) for c in wrapped_cols)
            row_h = max(16.0, max_lines * 10.0 + 6.0)

            if self.y + row_h > PAGE_HEIGHT - BOTTOM_MARGIN:
                self.ensure_space(row_h + header_h + 10, continuation_label=section_label)
                _render_header()

            fill_col = COLOR_LIGHT_BG if row_idx % 2 == 1 else COLOR_WHITE
            row_rect = pymupdf.Rect(MARGIN_X, self.y, PAGE_WIDTH - MARGIN_X, self.y + row_h)
            self.page.draw_rect(row_rect, color=COLOR_BORDER, fill=fill_col, width=0.4)

            cx = MARGIN_X + 4
            for lines, w in zip(wrapped_cols, col_widths, strict=True):
                ly = self.y + 11.0
                for line in lines:
                    self.page.insert_text(
                        (cx, ly),
                        line,
                        fontname="helv",
                        fontsize=7.6,
                        color=COLOR_DARK,
                    )
                    ly += 10.0
                cx += w
            self.y += row_h

        self.y += 10

    def finalize_bytes(self) -> bytes:
        total_pages = len(self.doc)
        gen_str = self.generated_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        for idx in range(total_pages):
            pg = self.doc[idx]
            fy = PAGE_HEIGHT - 28.0
            pg.draw_line(
                (MARGIN_X, fy - 8),
                (PAGE_WIDTH - MARGIN_X, fy - 8),
                color=COLOR_BORDER,
                width=0.5,
            )
            pg.insert_text(
                (MARGIN_X, fy + 2),
                (
                    f"LabSense Non-Diagnostic Report | {self.report_identifier} "
                    f"| Generated {gen_str}"
                ),
                fontname="helv",
                fontsize=7.2,
                color=COLOR_SLATE,
            )
            pg.insert_text(
                (PAGE_WIDTH - MARGIN_X - 58, fy + 2),
                f"Page {idx + 1} of {total_pages}",
                fontname="helv",
                fontsize=7.5,
                color=COLOR_SLATE,
            )

        self.doc.set_metadata(
            {
                "title": self.title,
                "author": "LabSense Platform (Verified Longitudinal Analytics)",
                "subject": f"Longitudinal Laboratory History ({self.report_identifier})",
                "creator": "LabSense PyMuPDF Report Builder",
            }
        )
        return self.doc.tobytes(garbage=4, deflate=True)


def _format_interval_summary(pt: BiomarkerMeasurementPointResponse) -> str:
    ev = pt.reference_evaluation
    if ev.status == "evaluated":
        low = "-" if ev.reference_low is None else str(ev.reference_low)
        high = "-" if ev.reference_high is None else str(ev.reference_high)
        bounds = ev.reference_text or f"{low} - {high}"
        return f"[{ev.position}] {bounds} {ev.unit or ''} ({ev.source})"
    if ev.status == "uncertain":
        return f"[uncertain] {ev.rationale}"
    return "[missing] No lab range recorded"


def render_longitudinal_report_pdf(
    *,
    report_identifier: str,
    title: str,
    generated_at: datetime,
    requested_by_label: str,
    requested_by_role: str,
    patient_summary: dict[str, Any],
    organization_name: str | None,
    start_date: date | None,
    end_date: date | None,
    category_slug: str | None,
    overview: PatientAnalyticsOverviewResponse,
    ai_summary: AiSummaryResponse | None = None,
) -> bytes:
    """Build a professionally formatted, sandbox-safe longitudinal laboratory PDF report."""
    canvas = _ReportPdfCanvas(
        report_identifier=report_identifier,
        title=title,
        generated_at=generated_at,
    )

    # Top Title Banner
    banner_h = 54.0
    banner_rect = pymupdf.Rect(MARGIN_X, canvas.y, PAGE_WIDTH - MARGIN_X, canvas.y + banner_h)
    canvas.page.draw_rect(banner_rect, color=COLOR_NAVY, fill=COLOR_NAVY, width=1.0)
    canvas.page.insert_text(
        (MARGIN_X + 12, canvas.y + 22),
        sanitize_pdf_text(title)[:72],
        fontname="hebo",
        fontsize=14,
        color=COLOR_WHITE,
    )
    subtitle = (
        f"Report ID: {report_identifier}   |   "
        f"Generated: {generated_at.strftime('%Y-%m-%d %H:%M UTC')}   |   "
        f"Scope: {overview.scope_mode}"
    )
    canvas.page.insert_text(
        (MARGIN_X + 12, canvas.y + 40),
        sanitize_pdf_text(subtitle),
        fontname="helv",
        fontsize=8.2,
        color=(0.82, 0.90, 0.96),
    )
    canvas.y += banner_h + 12

    # Explicit Data Verification & Non-Diagnostic Boundary Notice
    canvas.draw_callout_box(
        "Verification & Clinical Boundary Notice",
        (
            "This report contains ONLY verified laboratory measurements explicitly confirmed "
            "by authorized clinical/laboratory personnel (is_verified=true from non-rejected "
            "reports). Pending, edited unapproved, rejected, or unverified OCR candidates "
            "are excluded. All comparisons and pattern indicators are mathematical observations "
            "only and do NOT constitute medical diagnosis or treatment advice."
        ),
        bg_color=COLOR_WARN_BG,
        border_color=COLOR_WARN_BORDER,
        title_color=(0.55, 0.28, 0.02),
    )

    # Authorized Patient, Requesting User & Scope Metadata
    contributing_labs = sorted(
        {
            pt.laboratory_name.strip()
            for s in overview.series
            for pt in s.measurements
            if pt.laboratory_name and pt.laboratory_name.strip()
        }
        | {
            pt.laboratory_name.strip()
            for pt in overview.unmapped_results
            if pt.laboratory_name and pt.laboratory_name.strip()
        }
    )
    window_label = (
        f"{start_date.isoformat() if start_date else 'Earliest'} to "
        f"{end_date.isoformat() if end_date else 'Latest'}"
        if (start_date or end_date)
        else "All Verified Dates"
    )
    dob_str = (
        patient_summary["date_of_birth"].isoformat()
        if patient_summary.get("date_of_birth")
        else "Not recorded"
    )

    canvas.draw_section_heading("1. Patient, Organization & Report Metadata")
    canvas.draw_key_value_grid(
        [
            ("Patient Name", str(patient_summary.get("full_name") or "Authorized Patient")),
            ("Medical Record Number (MRN)", str(patient_summary.get("mrn") or "Not recorded")),
            ("Date of Birth", dob_str),
            ("Biological Sex", str(patient_summary.get("sex") or "Not recorded")),
            ("Requested By", f"{requested_by_label} ({requested_by_role})"),
            ("Organization Context", organization_name or "Patient Multi-Laboratory Self-Scope"),
            ("Selected Date Window", window_label),
            ("Category Filter", category_slug or "All Categories"),
            (
                "Contributing Laboratories",
                ", ".join(contributing_labs) if contributing_labs else "None in window",
            ),
            (
                "Verified Summary Counts",
                f"{overview.total_verified_results} pts | "
                f"{overview.canonical_biomarker_count} tests | "
                f"{overview.unmapped_result_count} unmapped | "
                f"{len(overview.flags)} flags",
            ),
        ]
    )

    # Handle Empty State Cleanly
    if overview.total_verified_results == 0:
        canvas.draw_callout_box(
            "No Verified Laboratory Measurements Found",
            (
                "Zero confirmed laboratory test results matched the selected patient, tenant "
                "scope, date range, or category filter. Unconfirmed OCR candidates are "
                "intentionally excluded until reviewed and approved by clinical/lab personnel."
            ),
        )
        return canvas.finalize_bytes()

    # Section 2: Historical Biomarker Trends & Neutral Comparisons
    if overview.series:
        canvas.draw_section_heading("2. Biomarker Longitudinal Trends & Comparisons")
        trend_rows: list[list[str]] = []
        for ser in overview.series:
            comp = ser.comparison
            if comp and comp.comparison_status == "compared":
                pct_str = (
                    f"{comp.percentage_change}%"
                    if comp.percentage_change is not None
                    else (comp.percentage_change_note or "N/A (baseline=0)")
                )
                delta_str = (
                    f"{comp.absolute_difference} {comp.comparable_unit or ''} "
                    f"({comp.direction}; {pct_str})"
                )
            elif comp:
                comp_note = comp.percentage_change_note or "Not mathematically comparable"
                delta_str = f"{comp.comparison_status}: {comp_note}"
            else:
                delta_str = "Single measurement (insufficient baseline for delta)"

            if ser.latest_measurement:
                lm = ser.latest_measurement
                latest_str = (
                    f"{lm.original_value_text} {lm.original_unit} "
                    f"({lm.measurement_date.date().isoformat()})"
                )
            else:
                latest_str = "-"
            iv_summary = (
                _format_interval_summary(ser.latest_measurement)
                if ser.latest_measurement
                else "missing"
            )
            unit_note = ser.display_unit or (
                f"Incompatible ({ser.unit_incompatibility_reason or 'mixed units'})"
            )
            trend_rows.append(
                [
                    f"{ser.canonical_name} ({ser.canonical_code or '-'})",
                    str(ser.measurement_count),
                    unit_note,
                    latest_str,
                    delta_str,
                    iv_summary,
                ]
            )

        canvas.draw_table(
            headers=[
                "Biomarker",
                "Pts",
                "Series Unit",
                "Latest Result",
                "Comparison (Non-Clinical)",
                "Reference Status",
            ],
            col_widths=[95.0, 26.0, 68.0, 92.0, 118.0, 116.0],
            rows=trend_rows,
            section_label="Biomarker Trends",
        )

    # Section 3: Detailed Verified Measurements
    all_points: list[BiomarkerMeasurementPointResponse] = []
    for ser in overview.series:
        all_points.extend(ser.measurements)
    all_points.extend(overview.unmapped_results)
    all_points.sort(key=lambda p: p.measurement_date)

    conversion_rows: list[list[str]] = []
    measurement_rows: list[list[str]] = []
    for pt in all_points:
        test_label = (
            f"{pt.canonical_name} ({pt.canonical_code})"
            if pt.canonical_name
            else f"{pt.raw_parameter_name} [Unmapped]"
        )
        orig_str = f"{pt.original_value_text} {pt.original_unit}".strip()
        if pt.unit_conversion_applied and pt.comparable_numeric_value is not None:
            comp_str = f"{pt.comparable_numeric_value} {pt.comparable_unit or ''} (conv.)"
            prov = pt.conversion_provenance or {}
            conversion_rows.append(
                [
                    pt.measurement_date.date().isoformat(),
                    test_label,
                    f"{orig_str} -> {pt.comparable_numeric_value} {pt.comparable_unit or ''}",
                    str(prov.get("formula_description") or "Validated analyte conversion rule"),
                    str(prov.get("scientific_basis") or "Stored conversion provenance"),
                    str(prov.get("rule_id") or "-"),
                ]
            )
        elif pt.chart_compatible and pt.comparable_numeric_value is not None:
            comp_str = f"{pt.comparable_numeric_value} {pt.comparable_unit or ''}"
        else:
            comp_str = pt.unit_compatibility_note

        lab_str = f"{pt.laboratory_name or 'Unspecified'} ({pt.report_code})"
        measurement_rows.append(
            [
                f"{pt.measurement_date.date().isoformat()} ({pt.measurement_date_source})",
                test_label,
                orig_str,
                comp_str,
                _format_interval_summary(pt),
                lab_str,
            ]
        )

    canvas.draw_section_heading("3. Verified Laboratory Measurements")
    canvas.draw_table(
        headers=[
            "Date",
            "Test Name",
            "Original Value",
            "Comparable Value",
            "Reference Interval Evaluation",
            "Laboratory / Code",
        ],
        col_widths=[72.0, 95.0, 68.0, 76.0, 122.0, 82.0],
        rows=measurement_rows,
        section_label="Verified Measurements",
    )

    # Section 4: Unit Conversion Provenance
    if conversion_rows:
        canvas.draw_section_heading("4. Unit Conversion Provenance")
        canvas.draw_paragraph(
            "Converted values retain their original laboratory measurements verbatim above "
            "and rely solely on explicit analyte-specific conversion rules from the catalogue.",
            fontsize=8.2,
            color=COLOR_SLATE,
        )
        canvas.draw_table(
            headers=["Date", "Biomarker", "Conversion", "Formula", "Scientific Basis", "Rule ID"],
            col_widths=[60.0, 85.0, 90.0, 110.0, 100.0, 70.0],
            rows=conversion_rows,
            section_label="Conversion Provenance",
        )

    # Section 5: Non-Diagnostic Mathematical Pattern Indicators
    if overview.flags:
        canvas.draw_section_heading("5. Mathematical Screening Indicators (Non-Diagnostic)")
        flag_rows: list[list[str]] = []
        for fl in overview.flags:
            flag_rows.append(
                [
                    fl.canonical_name,
                    fl.flag_type,
                    fl.title,
                    fl.explanation,
                    f"{fl.rule_basis} | {fl.non_diagnostic_notice}",
                ]
            )
        canvas.draw_table(
            headers=["Biomarker", "Type", "Indicator", "Explanation", "Rule Basis & Disclaimer"],
            col_widths=[70.0, 96.0, 92.0, 129.0, 128.0],
            rows=flag_rows,
            section_label="Mathematical Indicators",
        )

    # Optional Section 6: AI-Assisted Educational & Analytical Summary (Non-Diagnostic)
    if ai_summary is not None:
        canvas.draw_section_heading("6. AI-Assisted Educational Summary (Non-Diagnostic)")
        canvas.draw_callout_box(
            "AI Summary Provenance & Separation Notice",
            (
                f"Summary ID: {ai_summary.summary_identifier} | Provider: "
                f"{ai_summary.provider_name} ({ai_summary.model_name}). "
                f"{ai_summary.non_diagnostic_disclaimer}"
            ),
            bg_color=COLOR_WARN_BG,
            border_color=COLOR_WARN_BORDER,
            title_color=(0.55, 0.28, 0.02),
        )
        ai_rows: list[list[str]] = [
            [
                "Overall Summary",
                ai_summary.summary.overall_summary.evidence_category,
                ai_summary.summary.overall_summary.statement,
                ", ".join(
                    str(rid)[:8]
                    for rid in ai_summary.summary.overall_summary.source_result_ids[:6]
                )
                or "-",
            ]
        ]
        for group_label, items in (
            ("Verified Finding", ai_summary.summary.important_measurements),
            ("Outside Interval", ai_summary.summary.outside_reference_measurements),
            ("Historical Change", ai_summary.summary.historical_changes),
            ("Pattern Flag", ai_summary.summary.mathematical_pattern_flags),
            ("Missing / Uncertain", ai_summary.summary.missing_data_and_limitations),
        ):
            for item in items:
                ai_rows.append(
                    [
                        f"{group_label}: {item.title}",
                        item.evidence_category,
                        item.statement,
                        ", ".join(str(rid)[:8] for rid in item.source_result_ids[:4]) or "-",
                    ]
                )
        for edu in ai_summary.summary.educational_explanations:
            ai_rows.append(
                [
                    f"Education: {edu.test_name}",
                    edu.evidence_category,
                    edu.explanation,
                    ", ".join(str(rid)[:8] for rid in edu.related_result_ids[:4]) or "-",
                ]
            )
        canvas.draw_table(
            headers=["Section / Topic", "Category", "Grounded Narrative", "Source Result Refs"],
            col_widths=[115.0, 88.0, 224.0, 88.0],
            rows=ai_rows,
            section_label="AI Educational Summary",
        )

    return canvas.finalize_bytes()
