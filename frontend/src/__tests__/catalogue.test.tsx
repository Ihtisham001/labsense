import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import CataloguePage from "@/app/catalogue/page";
import { TenantProvider } from "@/components/providers/TenantContext";
import { OcrReviewPanel } from "@/components/records/OcrReviewPanel";
import { resetClientAuthState } from "@/lib/api";
import type { ExtractedLabCandidate, MedicalDocumentRecord } from "@/types/labsense";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/catalogue",
  useSearchParams: () => new URLSearchParams(""),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const DOCTOR_USER = {
  id: "55555555-5555-5555-5555-555555555555",
  email: "cat.doctor@example.org",
  full_name: "Dr. Catalogue",
  role: "doctor",
  is_active: true,
  created_at: "2026-12-08T00:00:00Z",
  last_login_at: "2026-12-08T00:00:00Z",
};

const PATIENT_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "cat.patient@example.org",
  full_name: "Catalogue Patient",
  role: "patient",
  is_active: true,
  created_at: "2026-12-08T00:00:00Z",
  last_login_at: "2026-12-08T00:00:00Z",
};

const ORG_ID = "22222222-2222-2222-2222-222222222222";
const GLU_PARAM_ID = "aaaa1111-1111-4111-8111-aaaaaaaaaaaa";
const ALT_PARAM_ID = "bbbb2222-2222-4222-8222-bbbbbbbbbbbb";

const ORGS = [
  {
    id: ORG_ID,
    name: "Alpha Diagnostic Lab",
    organization_type: "diagnostic_lab",
    registration_identifier: "ALPHA-01",
    status: "active",
    created_at: "2026-12-08T00:00:00Z",
    updated_at: "2026-12-08T00:00:00Z",
    membership_role: "doctor",
    membership_status: "active",
  },
];

const CATEGORIES = [
  { slug: "blood_glucose", name: "Blood Glucose", test_count: 1 },
  { slug: "liver_function", name: "Liver Function", test_count: 1 },
];

const TESTS = [
  {
    id: GLU_PARAM_ID,
    code: "GLU_FASTING",
    name: "Fasting Glucose",
    category: "Blood Glucose",
    category_slug: "blood_glucose",
    loinc_code: "1558-6",
    value_type: "numeric",
    standard_unit: "mg/dL",
    description: "Fasting plasma glucose concentration.",
    is_active: true,
    aliases: ["FBS", "Fasting Blood Sugar"],
    conversion_rule_count: 2,
  },
  {
    id: ALT_PARAM_ID,
    code: "ALT",
    name: "ALT",
    category: "Liver Function",
    category_slug: "liver_function",
    loinc_code: "1742-6",
    value_type: "numeric",
    standard_unit: "U/L",
    description: "Alanine aminotransferase enzyme activity.",
    is_active: true,
    aliases: ["SGPT"],
    conversion_rule_count: 1,
  },
];

describe("Laboratory Test Catalogue and OCR Standardization UI", () => {
  it("renders categories, searches tests, displays conversion rules, and allows staff reference interval creation", async () => {
    document.cookie = "labsense_csrf_token=test-csrf";
    let intervalsCreated = false;
    const intervals: unknown[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method || "GET").toUpperCase();

      if (url.endsWith("/api/v1/auth/refresh")) {
        return new Response(
          JSON.stringify({
            access_token: "tok",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "test-csrf",
            user: DOCTOR_USER,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return new Response(JSON.stringify(DOCTOR_USER), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/organizations")) {
        return new Response(JSON.stringify(ORGS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/catalogue/categories")) {
        return new Response(JSON.stringify(CATEGORIES), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/catalogue/units")) {
        return new Response(
          JSON.stringify([
            {
              id: "u1",
              code: "mg/dL",
              display_name: "Milligrams per deciliter",
              dimension: "mass_concentration",
              is_active: true,
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/catalogue/tests/")) {
        const isAlt = url.includes(ALT_PARAM_ID);
        const baseTest = isAlt ? TESTS[1] : TESTS[0];
        return new Response(
          JSON.stringify({
            ...baseTest,
            alias_records: isAlt
              ? [
                  {
                    id: "a2",
                    parameter_id: ALT_PARAM_ID,
                    canonical_test_name: "ALT",
                    canonical_test_code: "ALT",
                    alias_name: "SGPT",
                    normalized_alias: "sgpt",
                    is_ambiguous: false,
                    match_priority: 100,
                    notes: null,
                  },
                ]
              : [
                  {
                    id: "a1",
                    parameter_id: GLU_PARAM_ID,
                    canonical_test_name: "Fasting Glucose",
                    canonical_test_code: "GLU_FASTING",
                    alias_name: "FBS",
                    normalized_alias: "fbs",
                    is_ambiguous: false,
                    match_priority: 100,
                    notes: null,
                  },
                ],
            conversion_rules: isAlt
              ? []
              : [
                  {
                    id: "r1",
                    parameter_id: GLU_PARAM_ID,
                    parameter_code: "GLU_FASTING",
                    parameter_name: "Fasting Glucose",
                    from_unit: "mmol/L",
                    to_unit: "mg/dL",
                    multiplier: "18.01560000",
                    offset_value: "0.00000000",
                    formula_description: "Multiply mmol/L by 18.0156 to obtain mg/dL",
                    scientific_basis: "D-glucose molar mass 180.156 g/mol",
                    is_active: true,
                  },
                ],
            reference_intervals: isAlt ? [] : intervals,
            clinical_threshold_disclaimer:
              "Canonical test definitions do not invent authoritative normal ranges.",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/v1/catalogue/tests")) {
        const filtered = url.includes("category_slug=liver_function")
          ? [TESTS[1]]
          : url.includes("q=SGPT")
            ? [TESTS[1]]
            : TESTS;
        return new Response(
          JSON.stringify({ items: filtered, total: filtered.length, offset: 0, limit: 100 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/api/v1/catalogue/reference-intervals") && method === "POST") {
        intervalsCreated = true;
        const created = {
          id: "iv-1",
          organization_id: ORG_ID,
          parameter_id: GLU_PARAM_ID,
          parameter_code: "GLU_FASTING",
          parameter_name: "Fasting Glucose",
          laboratory_name: "Alpha Chemistry Lab",
          unit: "mg/dL",
          interval_type: "lab_reference_interval",
          interval_disclaimer: "Informational only",
          sex_applicability: "all",
          age_min_years: null,
          age_max_years: null,
          reference_low: "70",
          reference_high: "99",
          reference_text: "70 - 99",
          source_note: null,
          is_active: true,
          created_at: "2026-12-08T00:00:00Z",
          updated_at: "2026-12-08T00:00:00Z",
        };
        intervals.push(created);
        return new Response(JSON.stringify(created), {
          status: 201,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <TenantProvider>
        <CataloguePage />
      </TenantProvider>,
    );

    await waitFor(() => {
      expect(screen.getAllByText("Fasting Glucose").length).toBeGreaterThan(0);
    });
    expect(await screen.findByText(/Multiply mmol\/L by 18.0156/i)).toBeInTheDocument();

    // Doctor can submit a laboratory reference interval cleanly.
    fireEvent.change(screen.getByLabelText("Laboratory name"), {
      target: { value: "Alpha Chemistry Lab" },
    });
    fireEvent.change(screen.getByLabelText("Reference low"), { target: { value: "70" } });
    fireEvent.change(screen.getByLabelText("Reference high"), { target: { value: "99" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Laboratory Interval" }));

    await waitFor(() => {
      expect(intervalsCreated).toBe(true);
      expect(screen.getByText("Alpha Chemistry Lab")).toBeInTheDocument();
    });

    // Category filter button filters canonical tests cleanly.
    fireEvent.click(screen.getByRole("button", { name: /Liver Function/i }));
    await waitFor(() => {
      expect(screen.queryByText("GLU_FASTING")).not.toBeInTheDocument();
    });
  });

  it("hides reference interval management controls from patient accounts", async () => {
    document.cookie = "labsense_csrf_token=test-csrf";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.endsWith("/api/v1/auth/refresh")) {
          return new Response(
            JSON.stringify({
              access_token: "ptok",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "test-csrf",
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
          return new Response(JSON.stringify(CATEGORIES), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/api/v1/catalogue/units")) {
          return new Response(JSON.stringify([]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/api/v1/catalogue/tests/")) {
          return new Response(
            JSON.stringify({
              ...TESTS[0],
              alias_records: [],
              conversion_rules: [],
              reference_intervals: [],
              clinical_threshold_disclaimer: "No invented ranges.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({ items: [TESTS[0]], total: 1, offset: 0, limit: 100 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    render(
      <TenantProvider>
        <CataloguePage />
      </TenantProvider>,
    );

    await waitFor(() => {
      expect(screen.getAllByText("Fasting Glucose").length).toBeGreaterThan(0);
    });
    expect(
      screen.queryByRole("button", { name: "Save Laboratory Interval" }),
    ).not.toBeInTheDocument();
  });

  it("supports confirming canonical mapping with unit conversion inside OcrReviewPanel", async () => {
    const doc: MedicalDocumentRecord = {
      id: "doc-1",
      patient_id: "pat-1",
      organization_id: ORG_ID,
      uploaded_by_user_id: DOCTOR_USER.id,
      document_category: "laboratory_report",
      document_type: "lab_report",
      original_filename: "fbs_si.pdf",
      mime_type: "application/pdf",
      file_size_bytes: 1024,
      sha256_checksum: "a".repeat(64),
      description: null,
      document_date: null,
      document_status: "active",
      created_at: "2026-12-08T00:00:00Z",
      updated_at: "2026-12-08T00:00:00Z",
      archived_at: null,
    };

    const candidate: ExtractedLabCandidate = {
      id: "cand-1",
      processing_job_id: "job-1",
      document_id: "doc-1",
      organization_id: ORG_ID,
      patient_id: "pat-1",
      test_name_original: "FBS",
      normalized_test_name: null,
      result_value_original: "5.5",
      is_numeric: true,
      numeric_value: "5.5",
      unit_original: "mmol/L",
      reference_range_original: "3.9 - 5.5",
      printed_flag: null,
      specimen: null,
      collection_date: null,
      page_number: 1,
      source_text: "FBS: 5.5 mmol/L (3.9 - 5.5)",
      ocr_confidence: null,
      parser_confidence: "0.9500",
      extraction_confidence: "0.9500",
      needs_review: false,
      review_notes: null,
      review_status: "pending",
      reviewed_by_user_id: null,
      reviewed_at: null,
      rejection_reason: null,
      suggested_parameter_id: GLU_PARAM_ID,
      suggested_parameter_code: "GLU_FASTING",
      suggested_parameter_name: "Fasting Glucose",
      suggested_standard_unit: "mg/dL",
      mapping_status: "suggested",
      mapping_confidence: "0.9200",
      mapping_rationale: "Matched curated alias 'FBS' -> Fasting Glucose (GLU_FASTING).",
      mapped_parameter_id: null,
      convert_to_standard_unit: false,
      unit_compatibility: {
        original_unit: "mmol/L",
        normalized_original_unit: "mmol/L",
        standard_unit: "mg/dL",
        is_compatible: true,
        conversion_available: true,
        formula_description: "Multiply mmol/L by 18.0156 to obtain mg/dL",
        note: "Conversion available",
      },
      confirmed_test_result_id: null,
      created_at: "2026-12-08T00:00:00Z",
      updated_at: "2026-12-08T00:00:00Z",
    };

    document.cookie = "labsense_csrf_token=test-csrf";
    let mappingBody: unknown = null;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.endsWith("/api/v1/auth/refresh")) {
          return new Response(
            JSON.stringify({
              access_token: "tok-ocr",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "test-csrf",
              user: DOCTOR_USER,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/api/v1/catalogue/tests")) {
          return new Response(
            JSON.stringify({ items: TESTS, total: TESTS.length, offset: 0, limit: 200 }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        if (url.includes("/extracted-results/cand-1/mapping")) {
          mappingBody = init?.body ? JSON.parse(String(init.body)) : null;
          return new Response(
            JSON.stringify({
              ...candidate,
              mapping_status: "confirmed",
              mapped_parameter_id: GLU_PARAM_ID,
              mapped_parameter_code: "GLU_FASTING",
              mapped_parameter_name: "Fasting Glucose",
              mapped_standard_unit: "mg/dL",
              convert_to_standard_unit: true,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          );
        }
        return new Response(
          JSON.stringify({
            document_id: "doc-1",
            processing_job: {
              id: "job-1",
              document_id: "doc-1",
              organization_id: ORG_ID,
              patient_id: "pat-1",
              status: "completed",
              processing_stage: "completed",
              extraction_method: "pymupdf_text",
              page_count: 1,
              extracted_text: "FBS: 5.5 mmol/L (3.9 - 5.5)",
              extracted_pages: [
                { page_number: 1, method: "embedded_text", text: "FBS: 5.5 mmol/L (3.9 - 5.5)" },
              ],
              error_code: null,
              error_message_safe: null,
              retry_count: 0,
              created_at: "2026-12-08T00:00:00Z",
              started_at: "2026-12-08T00:00:00Z",
              completed_at: "2026-12-08T00:00:00Z",
            },
            items: [candidate],
            confirmed_results: [],
            total: 1,
            offset: 0,
            limit: 50,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }),
    );

    render(<OcrReviewPanel document={doc} organizationId={ORG_ID} canReview={true} />);

    await waitFor(() => {
      expect(screen.getByText(/Suggested: Fasting Glucose/i)).toBeInTheDocument();
    });

    const convertCheckbox = screen.getByRole("checkbox");
    fireEvent.click(convertCheckbox);
    fireEvent.click(screen.getByRole("button", { name: "Confirm Map" }));

    await waitFor(() => {
      expect(mappingBody).toEqual({
        action: "confirm",
        parameter_id: GLU_PARAM_ID,
        convert_to_standard_unit: true,
      });
      expect(screen.getByText(/Mapped: Fasting Glucose/i)).toBeInTheDocument();
    });
  });
});
