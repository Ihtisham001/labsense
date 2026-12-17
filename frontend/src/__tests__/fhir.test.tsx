import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import FhirInteroperabilityPage from "@/app/fhir/page";
import { TenantProvider } from "@/components/providers/TenantContext";
import { resetClientAuthState } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/fhir",
  useSearchParams: () => new URLSearchParams(""),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const PATIENT_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "fhir.patient@example.org",
  full_name: "FHIR Patient",
  role: "patient",
  is_active: true,
  created_at: "2026-12-09T00:00:00Z",
  last_login_at: "2026-12-09T00:00:00Z",
};

const SAMPLE_CAPABILITIES = {
  fhir_version: "4.0.1",
  fhir_mime_type: "application/fhir+json",
  supported_resource_types: [
    "Patient",
    "Organization",
    "Practitioner",
    "DiagnosticReport",
    "Observation",
    "ServiceRequest",
    "DocumentReference",
    "Consent",
    "Bundle",
  ],
  supported_bundle_types: ["collection", "document", "transaction"],
  external_fhir_sync_live: false,
  inbound_fhir_writes_enabled: false,
  terminology_policy:
    "Strict non-guessing policy: validated LOINC and UCUM codes only from verified catalogue mappings.",
  validation_scope: "Local structural HL7 FHIR R4 validation.",
  disclaimer:
    "External FHIR server synchronization and inbound FHIR writes are not enabled.",
};

const SAMPLE_ENVELOPE = {
  export_record: {
    id: "exp-1",
    export_identifier: "LAB-FHIR-20261209-ABCD",
    patient_id: "pat-uuid-1",
    organization_id: null,
    requested_by_user_id: PATIENT_USER.id,
    requested_by_role: "patient",
    scope_mode: "patient_self_multi_lab",
    purpose: "clinical_review",
    fhir_version: "4.0.1",
    resource_type: "Bundle",
    target_resource_id: "pat-uuid-1",
    bundle_type: "collection",
    resource_count: 3,
    observation_count: 1,
    unmapped_terminology_count: 1,
    validation_status: "valid_with_warnings",
    validation_error_count: 0,
    validation_warning_count: 1,
    exported_at: "2026-12-09T05:00:00Z",
  },
  validation: {
    valid: true,
    structurally_valid: true,
    fhir_conformant: true,
    status: "valid_with_warnings",
    fhir_version: "4.0.1",
    validation_scope: "local_r4_structural_and_schema",
    schema_validation_engine:
      "fhir.resources.R4B (4.3.0) + LabSense R4 (4.0.1) invariants",
    external_server_accepted: null,
    resource_type: "Bundle",
    error_count: 0,
    warning_count: 1,
    terminology_mapped_count: 1,
    unmapped_terminology_count: 1,
    issues: [
      {
        severity: "warning",
        code: "unmapped-terminology",
        location: "Bundle.entry[2].resource.Observation.code",
        details:
          "Observation lacks a standard http://loinc.org coding; preserved local/raw code without guessing.",
        resource_type: "Observation",
        resource_id: "obs-1",
      },
    ],
  },
  terminology_issues: [
    {
      resource_type: "Observation",
      resource_id: "obs-1",
      code: "unmapped_parameter",
      raw_label: "Custom Marker X",
      parameter_code: null,
      reason: "Original verbatim label preserved without guessing LOINC.",
    },
  ],
  fhir_payload: {
    resourceType: "Bundle",
    id: "bundle-1",
    type: "collection",
    entry: [
      {
        resource: {
          resourceType: "Patient",
          id: "pat-uuid-1",
          name: [{ text: "FHIR Patient" }],
        },
      },
      {
        resource: {
          resourceType: "DiagnosticReport",
          id: "dr-1",
          status: "final",
        },
      },
      {
        resource: {
          resourceType: "Observation",
          id: "obs-1",
          status: "final",
          code: { text: "Custom Marker X" },
        },
      },
    ],
  },
};

function renderAuthenticatedFhirPage(fetchMock: ReturnType<typeof vi.fn>) {
  document.cookie = "labsense_csrf_token=csrf-fhir";
  vi.stubGlobal("fetch", fetchMock);
  return render(
    <TenantProvider>
      <FhirInteroperabilityPage />
    </TenantProvider>,
  );
}

describe("FhirInteroperabilityPage", () => {
  it("renders capabilities, exports patient FHIR Bundle, displays validation & terminology warnings, and validates JSON", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/auth/refresh")) {
        return new Response(
          JSON.stringify({
            access_token: "tok-fhir",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "csrf-fhir",
            user: PATIENT_USER,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/auth/me")) {
        return new Response(JSON.stringify(PATIENT_USER), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/organizations")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/fhir/capabilities")) {
        return new Response(JSON.stringify(SAMPLE_CAPABILITIES), { status: 200 });
      }
      if (url.includes("/fhir/patients/me/exports")) {
        return new Response(
          JSON.stringify({ items: [SAMPLE_ENVELOPE.export_record], total: 1 }),
          { status: 200 },
        );
      }
      if (url.includes("/fhir/patients/me/bundle")) {
        return new Response(JSON.stringify(SAMPLE_ENVELOPE), { status: 200 });
      }
      if (url.endsWith("/fhir/validate") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            valid: true,
            status: "valid",
            fhir_version: "4.0.1",
            resource_type: "Bundle",
            error_count: 0,
            warning_count: 0,
            unmapped_terminology_count: 0,
            issues: [],
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
    });

    renderAuthenticatedFhirPage(fetchMock);

    await waitFor(() => {
      expect(screen.getByText(/HL7 FHIR R4 Interoperability/i)).toBeInTheDocument();
      expect(
        screen.getByText(/Local Export Only \(No External Server Sync\)/i),
      ).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Export FHIR R4 Bundle/i }));

    await waitFor(() => {
      expect(screen.getByText(/Resource Inspector \(3\)/i)).toBeInTheDocument();
      expect(screen.getByText("Structurally Valid")).toBeInTheDocument();
      expect(screen.getByText("FHIR-Conformant (Local R4)")).toBeInTheDocument();
      expect(screen.getByText(/Terminology Mapped: 1/)).toBeInTheDocument();
      expect(screen.getByText(/Terminology Unmapped: 1/)).toBeInTheDocument();
      expect(screen.getByText("Exported Locally")).toBeInTheDocument();
      expect(screen.getByText("External Server: Not Submitted")).toBeInTheDocument();
      expect(
        screen.getByText(/Unmapped Terminology Transparency \(1\)/i),
      ).toBeInTheDocument();
      expect(screen.getAllByText(/Custom Marker X/).length).toBeGreaterThan(0);
      expect(screen.getByText(/LAB-FHIR-20261209-ABCD/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Validate JSON Payload/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/Local R4 validation finished: valid \(0 errors, 0 warnings\)/i),
      ).toBeInTheDocument();
    });
  });

  it("displays clear API error state when export is rejected due to missing consent", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/auth/refresh")) {
        return new Response(
          JSON.stringify({
            access_token: "tok-fhir",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "csrf-fhir",
            user: PATIENT_USER,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/auth/me")) {
        return new Response(JSON.stringify(PATIENT_USER), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/organizations")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/fhir/capabilities")) {
        return new Response(JSON.stringify(SAMPLE_CAPABILITIES), { status: 200 });
      }
      if (url.includes("/fhir/patients/me/exports")) {
        return new Response(JSON.stringify({ items: [], total: 0 }), { status: 200 });
      }
      if (url.includes("/fhir/patients/me/bundle")) {
        return new Response(
          JSON.stringify({
            error: {
              code: "consent_required",
              message:
                "Active patient consent is required for this organization and purpose.",
            },
          }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
    });

    renderAuthenticatedFhirPage(fetchMock);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Export FHIR R4 Bundle/i })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Export FHIR R4 Bundle/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        /Active patient consent is required for this organization and purpose/i,
      );
    });
  });
});
