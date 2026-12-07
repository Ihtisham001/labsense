import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import AnalyticsPage from "@/app/analytics/page";
import { TenantProvider } from "@/components/providers/TenantContext";
import { resetClientAuthState } from "@/lib/api";
import type {
  AnalyticalPatternFlagRecord,
  BiomarkerMeasurementPointRecord,
  PatientAnalyticsOverviewRecord,
} from "@/types/labsense";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/analytics",
  useSearchParams: () => new URLSearchParams(""),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const PATIENT_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "pat.analytics@example.org",
  full_name: "Analytics Patient",
  role: "patient",
  is_active: true,
  created_at: "2026-12-08T00:00:00Z",
  last_login_at: "2026-12-08T00:00:00Z",
};

const HGB_PARAM_ID = "aaaa1111-1111-4111-8111-aaaaaaaaaaaa";
const A1C_PARAM_ID = "bbbb2222-2222-4222-8222-bbbbbbbbbbbb";

const HGB_PREV: BiomarkerMeasurementPointRecord = {
  result_id: "res-1",
  report_id: "rep-1",
  document_id: null,
  organization_id: "org-1",
  laboratory_name: "Alpha Lab",
  report_code: "A-01",
  measurement_date: "2026-01-15T09:00:00Z",
  measurement_date_source: "collected_at",
  parameter_id: HGB_PARAM_ID,
  canonical_code: "HGB",
  canonical_name: "Hemoglobin",
  category: "Complete Blood Count (CBC)",
  category_slug: "cbc",
  raw_parameter_name: "Hb",
  is_numeric: true,
  original_value_text: "13.5",
  original_numeric_value: "13.5",
  original_unit: "g/dL",
  comparable_numeric_value: "13.5",
  comparable_unit: "g/dL",
  unit_conversion_applied: false,
  chart_compatible: true,
  unit_compatibility_note: "Original unit matches series display unit.",
  printed_flag: null,
  reference_evaluation: {
    status: "evaluated",
    source: "org_lab_interval",
    interval_id: "iv-1",
    laboratory_name: "Beta Diagnostics",
    unit: "g/dL",
    sex_applicability: "female",
    age_min_years: null,
    age_max_years: null,
    reference_low: "12.0",
    reference_high: "15.5",
    reference_text: "12.0 - 15.5",
    position: "within_reference",
    rationale: "Matched Beta Diagnostics interval",
    disclaimer: "Laboratory reference interval comparison only.",
  },
};

const HGB_LATEST: BiomarkerMeasurementPointRecord = {
  result_id: "res-2",
  report_id: "rep-2",
  document_id: null,
  organization_id: "org-1",
  laboratory_name: "Beta Diagnostics",
  report_code: "B-02",
  measurement_date: "2026-06-01T09:00:00Z",
  measurement_date_source: "collected_at",
  parameter_id: HGB_PARAM_ID,
  canonical_code: "HGB",
  canonical_name: "Hemoglobin",
  category: "Complete Blood Count (CBC)",
  category_slug: "cbc",
  raw_parameter_name: "Hemoglobin",
  is_numeric: true,
  original_value_text: "11.5",
  original_numeric_value: "11.5",
  original_unit: "g/dL",
  comparable_numeric_value: "11.5",
  comparable_unit: "g/dL",
  unit_conversion_applied: false,
  chart_compatible: true,
  unit_compatibility_note: "Original unit matches series display unit.",
  printed_flag: "L",
  reference_evaluation: {
    status: "evaluated",
    source: "org_lab_interval",
    interval_id: "iv-1",
    laboratory_name: "Beta Diagnostics",
    unit: "g/dL",
    sex_applicability: "female",
    age_min_years: null,
    age_max_years: null,
    reference_low: "12.0",
    reference_high: "15.5",
    reference_text: "12.0 - 15.5",
    position: "below_reference",
    rationale: "Matched Beta Diagnostics interval",
    disclaimer: "Laboratory reference interval comparison only.",
  },
};

const HGB_FLAG: AnalyticalPatternFlagRecord = {
  flag_id: "flag-1",
  parameter_id: HGB_PARAM_ID,
  canonical_code: "HGB",
  canonical_name: "Hemoglobin",
  flag_type: "outside_reference_interval",
  severity: "attention",
  title: "Hemoglobin outside laboratory reference interval",
  explanation: "11.5 g/dL lies below lower bound 12.0 g/dL.",
  rule_basis: "Numeric bound check",
  measurement_date: "2026-06-01T09:00:00Z",
  result_id: "res-2",
  non_diagnostic_notice: "Mathematical observation only.",
};

const A1C_POINT: BiomarkerMeasurementPointRecord = {
  result_id: "res-3",
  report_id: "rep-3",
  document_id: null,
  organization_id: "org-2",
  laboratory_name: "Gamma Lab",
  report_code: "G-01",
  measurement_date: "2026-06-01T09:00:00Z",
  measurement_date_source: "collected_at",
  parameter_id: A1C_PARAM_ID,
  canonical_code: "HBA1C",
  canonical_name: "HbA1c",
  category: "Blood Glucose",
  category_slug: "blood_glucose",
  raw_parameter_name: "HbA1c",
  is_numeric: true,
  original_value_text: "5.7",
  original_numeric_value: "5.7",
  original_unit: "%",
  comparable_numeric_value: "5.7",
  comparable_unit: "%",
  unit_conversion_applied: false,
  chart_compatible: true,
  unit_compatibility_note: "Original unit matches series display unit.",
  printed_flag: null,
  reference_evaluation: {
    status: "missing",
    source: "none",
    interval_id: null,
    laboratory_name: null,
    unit: null,
    sex_applicability: null,
    age_min_years: null,
    age_max_years: null,
    reference_low: null,
    reference_high: null,
    reference_text: null,
    position: "unclassified",
    rationale: "No applicable laboratory reference interval available.",
    disclaimer: "Laboratory reference interval comparison only.",
  },
};

const MOCK_OVERVIEW: PatientAnalyticsOverviewRecord = {
  patient_id: "pat-001",
  scope_organization_id: null,
  scope_mode: "patient_self_multi_lab",
  start_date: null,
  end_date: null,
  total_verified_results: 3,
  canonical_biomarker_count: 2,
  unmapped_result_count: 0,
  categories: [
    { slug: "cbc", name: "Complete Blood Count (CBC)", biomarker_count: 1, measurement_count: 2 },
    { slug: "blood_glucose", name: "Blood Glucose", biomarker_count: 1, measurement_count: 1 },
  ],
  series: [
    {
      group_key: "param:HGB",
      is_canonical: true,
      parameter_id: HGB_PARAM_ID,
      canonical_code: "HGB",
      canonical_name: "Hemoglobin",
      category: "Complete Blood Count (CBC)",
      category_slug: "cbc",
      standard_unit: "g/dL",
      display_unit: "g/dL",
      unit_compatible: true,
      unit_incompatibility_reason: null,
      measurement_count: 2,
      latest_measurement: HGB_LATEST,
      previous_measurement: HGB_PREV,
      comparison: {
        parameter_id: HGB_PARAM_ID,
        canonical_code: "HGB",
        canonical_name: "Hemoglobin",
        comparison_status: "compared",
        previous_measurement: HGB_PREV,
        latest_measurement: HGB_LATEST,
        comparable_unit: "g/dL",
        absolute_difference: "-2.0000",
        percentage_change: "-14.81",
        percentage_change_note: null,
        direction: "decreased",
        reference_interval_context: null,
        interpretation_disclaimer:
          "Numerical change describes mathematical difference only; not clinical judgment.",
      },
      active_reference_interval: HGB_LATEST.reference_evaluation,
      measurements: [HGB_PREV, HGB_LATEST],
      flags: [HGB_FLAG],
    },
    {
      group_key: "param:HBA1C",
      is_canonical: true,
      parameter_id: A1C_PARAM_ID,
      canonical_code: "HBA1C",
      canonical_name: "HbA1c",
      category: "Blood Glucose",
      category_slug: "blood_glucose",
      standard_unit: "%",
      display_unit: "%",
      unit_compatible: true,
      unit_incompatibility_reason: null,
      measurement_count: 1,
      latest_measurement: A1C_POINT,
      previous_measurement: null,
      comparison: null,
      active_reference_interval: null,
      measurements: [A1C_POINT],
      flags: [],
    },
  ],
  unmapped_results: [],
  flags: [HGB_FLAG],
  non_diagnostic_disclaimer: "Mathematical summary only; never diagnostic.",
};

describe("Longitudinal Biomarker Analytics Workspace", () => {
  it("loads authorized patient longitudinal series, renders charts/flags/comparison, and supports filtering", async () => {
    document.cookie = "labsense_csrf_token=csrf-analytics";
    const requestedUrls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : input.toString();
        requestedUrls.push(url);
        if (url.endsWith("/api/v1/auth/refresh")) {
          return new Response(
            JSON.stringify({
              access_token: "pat-tok",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-analytics",
              user: PATIENT_USER,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(JSON.stringify(PATIENT_USER), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/api/v1/organizations")) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/api/v1/catalogue/categories")) {
          return new Response(JSON.stringify(MOCK_OVERVIEW.categories), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/api/v1/analytics/patients/me/overview")) {
          const payload = url.includes("category_slug=blood_glucose")
            ? {
                ...MOCK_OVERVIEW,
                series: [MOCK_OVERVIEW.series[1]],
                canonical_biomarker_count: 1,
                total_verified_results: 1,
                flags: [],
              }
            : MOCK_OVERVIEW;
          return new Response(JSON.stringify(payload), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(
      <TenantProvider>
        <AnalyticsPage />
      </TenantProvider>,
    );

    await waitFor(() => {
      expect(screen.getAllByText("Hemoglobin").length).toBeGreaterThan(0);
    });
    expect(screen.getByText(/Patient Self-Access \(multi-laboratory\)/i)).toBeInTheDocument();
    expect(screen.getByText("Hemoglobin outside laboratory reference interval")).toBeInTheDocument();
    expect(screen.getByText(/-14.81% change/i)).toBeInTheDocument();
    expect(screen.getByText("Beta Diagnostics")).toBeInTheDocument();

    // Category filter invokes backend filter query and updates displayed biomarker.
    fireEvent.click(screen.getByRole("button", { name: "Blood Glucose" }));
    await waitFor(() => {
      expect(
        requestedUrls.some((u) => u.includes("category_slug=blood_glucose")),
      ).toBe(true);
      expect(screen.getAllByText("HbA1c").length).toBeGreaterThan(0);
    });
  });

  it("renders synthetic demonstration fallback notice when unauthenticated", () => {
    render(<AnalyticsPage />);
    expect(screen.getByText(/Synthetic Demo Mode/i)).toBeInTheDocument();
    expect(screen.getByText(/Hemoglobin \(Synthetic Trend\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Sign in to view verified patient trajectories/i)).toBeInTheDocument();
  });

  it("displays conversion provenance cleanly and rejects inverted date ranges without fetching", async () => {
    document.cookie = "labsense_csrf_token=csrf-analytics-2";
    const baseHgbSeries = MOCK_OVERVIEW.series[0];
    if (!baseHgbSeries) {
      throw new Error("Expected base Hemoglobin mock series");
    }
    const overviewWithConversion: PatientAnalyticsOverviewRecord = {
      ...MOCK_OVERVIEW,
      series: [
        {
          ...baseHgbSeries,
          measurements: [
            {
              ...HGB_PREV,
              original_value_text: "8.4",
              original_numeric_value: "8.4",
              original_unit: "mmol/L",
              comparable_numeric_value: "13.53",
              comparable_unit: "g/dL",
              unit_conversion_applied: true,
              conversion_provenance: {
                formula_description: "mmol/L * 1.6114 = g/dL",
                scientific_basis: "Hemoglobin monomer conversion",
              },
            },
            HGB_LATEST,
          ],
        },
      ],
    };

    const overviewFetchSpy = vi.fn();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.endsWith("/api/v1/auth/refresh")) {
          return new Response(
            JSON.stringify({
              access_token: "pat-tok-2",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-analytics-2",
              user: PATIENT_USER,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(JSON.stringify(PATIENT_USER), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/api/v1/organizations")) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/api/v1/catalogue/categories")) {
          return new Response(JSON.stringify(MOCK_OVERVIEW.categories), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/api/v1/analytics/patients/me/overview")) {
          overviewFetchSpy(url);
          return new Response(JSON.stringify(overviewWithConversion), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(
      <TenantProvider>
        <AnalyticsPage />
      </TenantProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText(/mmol\/L \* 1\.6114 = g\/dL/i)).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText("Filter start date"), {
      target: { value: "2026-09-01" },
    });
    await waitFor(() => {
      expect(overviewFetchSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
    });
    const fetchCountBeforeInvert = overviewFetchSpy.mock.calls.length;
    fireEvent.change(screen.getByLabelText("Filter end date"), {
      target: { value: "2026-01-01" },
    });

    await waitFor(() => {
      expect(
        screen.getByText("Filter start date cannot be after end date."),
      ).toBeInTheDocument();
    });
    expect(overviewFetchSpy.mock.calls.length).toBe(fetchCountBeforeInvert);
  });

  it("generates and downloads a verified longitudinal PDF report and displays report history", async () => {
    document.cookie = "labsense_csrf_token=csrf-report-ui";
    const generatedItem = {
      id: "rpt-uuid-1",
      report_identifier: "LS-RPT-20261208-AABB1122",
      patient_id: "pat-001",
      organization_id: null,
      requested_by_user_id: PATIENT_USER.id,
      requested_by_role: "patient",
      scope_mode: "patient_self_multi_lab",
      purpose: "clinical_review",
      title: "Annual Lab Summary PDF",
      category_slug: null,
      start_date: null,
      end_date: null,
      measurement_count: 3,
      biomarker_count: 2,
      unmapped_result_count: 0,
      flag_count: 1,
      summary_json: null,
      filename: "labsense_longitudinal_report_ls-rpt-20261208-aabb1122.pdf",
      mime_type: "application/pdf",
      file_size_bytes: 4096,
      sha256_checksum: "abc123",
      generated_at: "2026-12-08T01:00:00Z",
      created_at: "2026-12-08T01:00:00Z",
    };

    const originalCreateObjectURL = URL.createObjectURL;
    const originalRevokeObjectURL = URL.revokeObjectURL;
    const createObjectUrlMock = vi.fn(() => "blob:http://localhost:3000/mock-report");
    const revokeObjectUrlMock = vi.fn();
    URL.createObjectURL = createObjectUrlMock;
    URL.revokeObjectURL = revokeObjectUrlMock;
    const anchorClickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => {});

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.endsWith("/api/v1/auth/refresh")) {
          return new Response(
            JSON.stringify({
              access_token: "pat-rpt-tok",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-report-ui",
              user: PATIENT_USER,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/auth/me")) {
          return new Response(JSON.stringify(PATIENT_USER), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/api/v1/organizations")) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/api/v1/catalogue/categories")) {
          return new Response(JSON.stringify(MOCK_OVERVIEW.categories), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/api/v1/analytics/patients/me/overview")) {
          return new Response(JSON.stringify(MOCK_OVERVIEW), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/api/v1/reports/patients/me") && (!init || init.method === "GET")) {
          return new Response(
            JSON.stringify({ items: [], total: 0, offset: 0, limit: 15 }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.endsWith("/api/v1/reports/patients/me") && init?.method === "POST") {
          return new Response(JSON.stringify(generatedItem), {
            status: 201,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith(`/api/v1/reports/${generatedItem.id}/download`)) {
          return new Response("%PDF-1.4\n%%EOF\n", {
            status: 200,
            headers: {
              "Content-Type": "application/pdf",
              "Content-Disposition": `attachment; filename="${generatedItem.filename}"`,
            },
          });
        }
        return new Response("{}", { status: 404 });
      }),
    );

    render(
      <TenantProvider>
        <AnalyticsPage />
      </TenantProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("Longitudinal Laboratory PDF Report")).toBeInTheDocument();
    });
    expect(screen.getByText("Verified Measurements Only")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Report title"), {
      target: { value: "Annual Lab Summary PDF" },
    });
    const submitBtn = screen.getByRole("button", { name: /Generate & Download PDF/i });
    const form = submitBtn.closest("form");
    if (!form) {
      throw new Error("Expected report generation form");
    }
    fireEvent.submit(form);

    await waitFor(() => {
      expect(screen.getAllByText(/LS-RPT-20261208-AABB1122/i).length).toBeGreaterThanOrEqual(2);
      expect(createObjectUrlMock).toHaveBeenCalled();
      expect(anchorClickSpy).toHaveBeenCalled();
    });
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    anchorClickSpy.mockRestore();
  });
});
