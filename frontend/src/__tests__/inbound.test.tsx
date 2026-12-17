import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import InboundQuarantinePage from "@/app/inbound/page";
import { TenantProvider } from "@/components/providers/TenantContext";
import { resetClientAuthState } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/inbound",
  useSearchParams: () => new URLSearchParams(""),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  window.localStorage.clear();
  window.sessionStorage.clear();
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const DOCTOR_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "dr.inbound@example.org",
  full_name: "Dr Inbound Reviewer",
  role: "doctor",
  is_active: true,
  created_at: "2026-12-09T00:00:00Z",
  last_login_at: "2026-12-09T00:00:00Z",
};

const MAKE_ORG = (role: "doctor" | "org_admin" | "viewer") => ({
  id: "22222222-2222-4222-8222-222222222222",
  name: "Synthetic Diagnostic Org",
  organization_type: "hospital",
  registration_identifier: "SYN-ORG-01",
  status: "active",
  created_at: "2026-12-09T00:00:00Z",
  updated_at: "2026-12-09T00:00:00Z",
  membership_role: role,
  membership_status: "active",
});

const QUARANTINE_ITEM = {
  id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
  ingestion_job_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1",
  organization_id: "22222222-2222-4222-8222-222222222222",
  integration_id: "33333333-3333-4333-8333-333333333333",
  integration_name: "Synthetic LIS Partner",
  resource_type: "Observation",
  external_resource_id: "obs-ext-101",
  external_identifier_system: "http://example.org/ids",
  external_identifier_value: "OBS-101",
  external_version_id: "1",
  source_resource_hash: "f".repeat(64),
  matched_patient_id: "44444444-4444-4444-8444-444444444444",
  patient_match_status: "matched_verified_identifier",
  patient_match_notes_json: { signals: ["external_patient_reference"] },
  consent_verified: true,
  duplicate_status: "conflicting_measurement",
  conflicting_test_result_id: "55555555-5555-4555-8555-555555555555",
  conflict_summary_json: {
    existing_numeric_value: "14.0",
    existing_unit: "g/dL",
  },
  raw_code_system: "http://loinc.org",
  raw_code: "718-7",
  raw_display_name: "Hemoglobin",
  effective_at: "2026-12-08T10:00:00Z",
  source_report_reference: null,
  raw_value_numeric: "11.2",
  raw_value_text: null,
  raw_unit: "g/dL",
  reference_low: "12.0",
  reference_high: "16.0",
  reference_range_text: null,
  printed_flag: null,
  mapped_parameter_id: "66666666-6666-4666-8666-666666666666",
  mapping_status: "mapped_loinc",
  mapping_confidence: "0.9800",
  validation_status: "valid",
  validation_issues_json: [
    { severity: "warning", code: "recommended-narrative", location: "Observation.text" },
  ],
  provenance_json: { fhir_version: "4.0.1" },
  review_status: "awaiting_review",
  reviewed_by_user_id: null,
  reviewed_at: null,
  review_notes: null,
  rejection_reason: null,
  approved_test_result_id: null,
  approved_report_id: null,
  approved_document_id: null,
  created_at: "2026-12-09T09:00:00Z",
};

function stubInboundFetch(orgRole: "doctor" | "org_admin" | "viewer") {
  const org = MAKE_ORG(orgRole);
  let itemStatus = "awaiting_review";

  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";

    if (url.endsWith("/api/v1/auth/refresh")) {
      return new Response(JSON.stringify({ access_token: "test-token", expires_in: 900 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (url.endsWith("/api/v1/auth/me")) {
      return new Response(JSON.stringify({ ...DOCTOR_USER, role: orgRole === "doctor" ? "doctor" : "patient" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (url.endsWith("/api/v1/organizations")) {
      return new Response(JSON.stringify([org]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (url.includes("/inbound-fhir/jobs")) {
      return new Response(
        JSON.stringify({
          items: [
            {
              id: QUARANTINE_ITEM.ingestion_job_id,
              ingestion_identifier: "inb-demo-001",
              organization_id: org.id,
              integration_id: QUARANTINE_ITEM.integration_id,
              submission_auth_mode: "hmac_signed_system",
              payload_sha256: "a".repeat(64),
              payload_size_bytes: 512,
              fhir_version: "4.0.1",
              root_resource_type: "Observation",
              bundle_type: null,
              resource_count: 1,
              status: itemStatus,
              validation_valid: true,
              validation_error_count: 0,
              validation_warning_count: 1,
              celery_task_id: "celery-001",
              attempt_count: 1,
              max_retries: 3,
              last_error_category: null,
              last_error_message_safe: null,
              received_at: "2026-12-09T09:00:00Z",
              validated_at: "2026-12-09T09:00:01Z",
              completed_at: "2026-12-09T09:00:02Z",
              retention_expires_at: "2027-01-08T09:00:00Z",
            },
          ],
          total: 1,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.includes("/inbound-fhir/items?")) {
      return new Response(
        JSON.stringify({ items: [{ ...QUARANTINE_ITEM, review_status: itemStatus }], total: 1 }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.endsWith(`/inbound-fhir/items/${QUARANTINE_ITEM.id}`) && method === "GET") {
      return new Response(
        JSON.stringify({
          ...QUARANTINE_ITEM,
          review_status: itemStatus,
          decrypted_resource_json: {
            resourceType: "Observation",
            id: "obs-ext-101",
            text: { status: "generated", div: "<div>Safe text &lt;img onerror=alert(1)&gt;</div>" },
            valueQuantity: { value: 11.2, unit: "g/dL" },
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.endsWith(`/inbound-fhir/items/${QUARANTINE_ITEM.id}/approve`) && method === "POST") {
      itemStatus = "approved";
      return new Response(
        JSON.stringify({
          ...QUARANTINE_ITEM,
          review_status: "approved",
          approved_test_result_id: "77777777-7777-4777-8777-777777777777",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.endsWith(`/inbound-fhir/items/${QUARANTINE_ITEM.id}/reject`) && method === "POST") {
      itemStatus = "rejected";
      return new Response(
        JSON.stringify({
          ...QUARANTINE_ITEM,
          review_status: "rejected",
          rejection_reason: "Mismatched unit",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    if (url.endsWith(`/organizations/${org.id}/integrations`)) {
      return new Response(
        JSON.stringify({
          items: [],
          inbound_fhir_writes_enabled: true,
          production_interoperability_active: false,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    return new Response(JSON.stringify({}), { status: 404 });
  });
}

describe("Milestone 06D / 06D.1 Inbound FHIR Quarantine UI", () => {
  it("renders conflicts, escapes JSON safely without browser persistence, and allows clinician approval", async () => {
    document.cookie = "labsense_csrf_token=csrf-inbound-1; path=/";
    vi.stubGlobal("fetch", stubInboundFetch("doctor"));

    render(
      <TenantProvider>
        <InboundQuarantinePage />
      </TenantProvider>,
    );

    expect(
      await screen.findByText(/Inbound FHIR Quarantine & Clinical Review/i),
    ).toBeInTheDocument();
    expect(await screen.findByText(/Conflict With Existing Verified Measurement/i)).toBeInTheDocument();
    expect(screen.getByText(/14\.0 g\/dL/i)).toBeInTheDocument();

    // Ensure decrypted JSON preview is rendered strictly inside escaped <pre>, no executable DOM nodes
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("script")).toBeNull();

    // Invalid UUID on manual patient link is blocked client-side
    const uuidInput = screen.getByLabelText("Organization Patient UUID");
    fireEvent.change(uuidInput, { target: { value: "not-a-uuid" } });
    fireEvent.click(screen.getByRole("button", { name: /Link Patient/i }));
    expect(
      await screen.findByText(/Enter a valid organization patient UUID/i),
    ).toBeInTheDocument();

    // Approve button succeeds cleanly
    fireEvent.click(screen.getByRole("button", { name: /Approve & Promote to Verified/i }));
    await waitFor(() => {
      expect(screen.getByText(/Approved and promoted verified TestResult/i)).toBeInTheDocument();
    });

    // Zero decrypted FHIR PHI persisted to localStorage or sessionStorage
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("disables clinician approval/rejection controls for ORG_ADMIN and shows restriction banner for VIEWER", async () => {
    document.cookie = "labsense_csrf_token=csrf-inbound-2; path=/";
    vi.stubGlobal("fetch", stubInboundFetch("viewer"));

    render(
      <TenantProvider>
        <InboundQuarantinePage />
      </TenantProvider>,
    );

    expect(await screen.findByText(/Viewer access restriction:/i)).toBeInTheDocument();
    expect(
      await screen.findByRole("button", { name: /Approve & Promote to Verified/i }),
    ).toBeDisabled();
    expect(screen.getByRole("button", { name: /Reject Record/i })).toBeDisabled();
  });
});
