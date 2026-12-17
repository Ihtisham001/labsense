import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import SmartCallbackPage from "@/app/integrations/callback/page";
import { BiomarkerTrendPanel } from "@/components/analytics/BiomarkerTrendPanel";
import { TenantProvider } from "@/components/providers/TenantContext";
import { DocumentUploadCard } from "@/components/records/DocumentUploadCard";
import { resetClientAuthState } from "@/lib/api";
import {
  SMART_PENDING_STORAGE_KEY,
  type BiomarkerMeasurementPointRecord,
  type BiomarkerSeriesSummaryRecord,
  type ReferenceIntervalEvaluationRecord,
} from "@/types/labsense";

let mockSearchParams = "";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/integrations/callback",
  useSearchParams: () => new URLSearchParams(mockSearchParams),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  window.sessionStorage.clear();
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const DOCTOR_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "dr.audit@example.org",
  full_name: "Dr Security Audit",
  role: "doctor",
  is_active: true,
  created_at: "2026-12-09T00:00:00Z",
  last_login_at: "2026-12-09T00:00:00Z",
};

const ORG_MEMBERSHIP = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Audit Alpha Diagnostics",
  organization_type: "diagnostic_lab",
  registration_identifier: "AUD-01",
  status: "active",
  created_at: "2026-12-09T00:00:00Z",
  updated_at: "2026-12-09T00:00:00Z",
  membership_role: "doctor",
  membership_status: "active",
};

describe("Milestone 06F Frontend Security Regressions", () => {
  it("retains SMART OAuth code/state when URL search params scrub on mount during async auth load", async () => {
    // Reproduce real Next.js useSearchParams() behavior where replaceState clears URL searchParams!
    mockSearchParams = "code=live-code-123&state=live-state-456";
    window.history.replaceState(null, "", `/integrations/callback?${mockSearchParams}`);
    const origReplaceState = window.history.replaceState.bind(window.history);
    const spyReplace = vi.spyOn(window.history, "replaceState").mockImplementation((data, unused, url) => {
      origReplaceState(data, unused, url);
      if (typeof url === "string" && !url.includes("?")) {
        mockSearchParams = "";
      }
    });

    window.sessionStorage.setItem(
      SMART_PENDING_STORAGE_KEY,
      JSON.stringify({
        organizationId: ORG_MEMBERSHIP.id,
        integrationId: "33333333-3333-4333-8333-333333333333",
      }),
    );
    document.cookie = "labsense_csrf_token=csrf-audit-06f; path=/";

    const callbackPayloads: unknown[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/refresh")) {
        return new Response(
          JSON.stringify({ access_token: "test-access", expires_in: 900 }),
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
        return new Response(JSON.stringify([ORG_MEMBERSHIP]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/smart/callback")) {
        callbackPayloads.push(JSON.parse(String(init?.body ?? "{}")));
        return new Response(JSON.stringify({ name: "Audit Sandbox" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <TenantProvider>
        <SmartCallbackPage />
      </TenantProvider>,
    );

    expect(
      await screen.findByText(/SMART OAuth authorization succeeded/i),
    ).toBeInTheDocument();
    expect(callbackPayloads).toEqual([{ code: "live-code-123", state: "live-state-456" }]);
    expect(window.location.search).toBe("");
    await waitFor(() => {
      expect(window.sessionStorage.getItem(SMART_PENDING_STORAGE_KEY)).toBeNull();
    });
    spyReplace.mockRestore();
  });

  it("blocks invalid non-UUID patient targets in DocumentUploadCard before issuing upload requests", async () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);

    const { container } = render(
      <DocumentUploadCard
        organizationId={ORG_MEMBERSHIP.id}
        organizationName="Audit Alpha Diagnostics"
        patientId="../../evil/path"
        onUploaded={vi.fn()}
      />,
    );

    const fileInput = container.querySelector("#document-file-input") as HTMLInputElement;
    fireEvent.change(fileInput, {
      target: {
        files: [new File(["%PDF-1.4\n%test"], "panel.pdf", { type: "application/pdf" })],
      },
    });
    fireEvent.click(screen.getByRole("button", { name: "Upload Document" }));

    expect(
      await screen.findByText(/Enter a valid target Patient UUID before uploading/i),
    ).toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("resets BiomarkerTrendPanel comparison state when keyed across biomarker changes", () => {
    const missingRef: ReferenceIntervalEvaluationRecord = {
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
      rationale: "None",
      disclaimer: "Test reference disclaimer",
    };
    const m1: BiomarkerMeasurementPointRecord = {
      result_id: "r1",
      report_id: "rep1",
      document_id: null,
      organization_id: null,
      laboratory_name: "Alpha Lab",
      report_code: "RPT-1",
      measurement_date: "2026-10-01T00:00:00Z",
      measurement_date_source: "collected_at",
      parameter_id: "44444444-4444-4444-8444-444444444444",
      canonical_code: "HGB",
      canonical_name: "Hemoglobin",
      category: "Hematology",
      category_slug: "hematology",
      raw_parameter_name: "Hemoglobin",
      is_numeric: true,
      original_value_text: "13.0",
      original_numeric_value: "13.0",
      original_unit: "g/dL",
      comparable_numeric_value: "13.0",
      comparable_unit: "g/dL",
      unit_conversion_applied: false,
      conversion_provenance: null,
      chart_compatible: true,
      unit_compatibility_note: "Matches",
      printed_flag: null,
      reference_evaluation: missingRef,
    };
    const m2: BiomarkerMeasurementPointRecord = {
      ...m1,
      result_id: "r2",
      measurement_date: "2026-11-01T00:00:00Z",
      original_value_text: "14.0",
      original_numeric_value: "14.0",
      comparable_numeric_value: "14.0",
    };
    const baseSeries: BiomarkerSeriesSummaryRecord = {
      group_key: "hgb",
      is_canonical: true,
      parameter_id: "44444444-4444-4444-8444-444444444444",
      canonical_code: "HGB",
      canonical_name: "Hemoglobin",
      category: "Hematology",
      category_slug: "hematology",
      standard_unit: "g/dL",
      display_unit: "g/dL",
      unit_compatible: true,
      unit_incompatibility_reason: null,
      measurement_count: 2,
      previous_measurement: m1,
      latest_measurement: m2,
      active_reference_interval: missingRef,
      comparison: {
        parameter_id: "44444444-4444-4444-8444-444444444444",
        canonical_code: "HGB",
        canonical_name: "Hemoglobin",
        comparison_status: "compared",
        previous_measurement: m1,
        latest_measurement: m2,
        comparable_unit: "g/dL",
        absolute_difference: "1.0",
        percentage_change: "7.69",
        percentage_change_note: "Computed",
        direction: "increased",
        reference_interval_context: missingRef,
        interpretation_disclaimer: "Non-diagnostic mathematical comparison",
      },
      flags: [],
      measurements: [m1, m2],
    };

    const { rerender } = render(
      <BiomarkerTrendPanel
        key="pat1:self:hgb"
        patientId="55555555-5555-4555-8555-555555555555"
        organizationId={null}
        series={baseSeries}
      />,
    );
    expect(screen.getAllByText(/Hemoglobin/i).length).toBeGreaterThanOrEqual(1);

    rerender(
      <BiomarkerTrendPanel
        key="pat1:self:glu"
        patientId="55555555-5555-4555-8555-555555555555"
        organizationId={null}
        series={{
          ...baseSeries,
          group_key: "glu",
          canonical_code: "GLU",
          canonical_name: "Glucose",
          display_unit: "mg/dL",
        }}
      />,
    );
    expect(screen.getAllByText(/Glucose/i).length).toBeGreaterThanOrEqual(1);
  });
});
