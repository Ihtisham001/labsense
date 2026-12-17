import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import SmartCallbackPage from "@/app/integrations/callback/page";
import IntegrationsPage from "@/app/integrations/page";
import { TenantProvider } from "@/components/providers/TenantContext";
import { resetClientAuthState } from "@/lib/api";
import { SMART_PENDING_STORAGE_KEY } from "@/types/labsense";

let mockSearchParams = "";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/integrations",
  useSearchParams: () => new URLSearchParams(mockSearchParams),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const DOCTOR_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "dr.integration@example.org",
  full_name: "Dr Integration Test",
  role: "doctor",
  is_active: true,
  created_at: "2026-12-09T00:00:00Z",
  last_login_at: "2026-12-09T00:00:00Z",
};

const ORG_MEMBERSHIP = {
  id: "22222222-2222-4222-8222-222222222222",
  name: "Synthetic Diagnostic Org",
  organization_type: "hospital",
  registration_identifier: "SYN-ORG-01",
  status: "active",
  created_at: "2026-12-09T00:00:00Z",
  updated_at: "2026-12-09T00:00:00Z",
  membership_role: "doctor",
  membership_status: "active",
};

const SANDBOX_INTEGRATION = {
  id: "33333333-3333-4333-8333-333333333333",
  organization_id: ORG_MEMBERSHIP.id,
  name: "Isolated Local SMART + HAPI Sandbox",
  environment_type: "sandbox",
  is_local_sandbox: true,
  fhir_base_url: "http://hapi-fhir:8080/fhir",
  fhir_version: "4.0.1",
  auth_method: "smart_oauth2_pkce",
  smart_authorize_url: "http://127.0.0.1:8095/authorize",
  smart_token_url: "http://smart-sandbox:8095/token",
  smart_issuer: "http://smart-sandbox:8095",
  smart_jwks_url: "http://smart-sandbox:8095/jwks",
  smart_client_id: "labsense-sandbox-client",
  smart_scopes: "openid fhirUser offline_access patient/*.read user/*.write",
  smart_redirect_uri: "http://localhost:3000/integrations/callback",
  oidc_audience: null,
  has_client_secret: true,
  has_active_token: true,
  has_refresh_token: true,
  is_token_expired: false,
  token_expires_at: "2026-12-10T01:00:00Z",
  token_scope: "openid fhirUser",
  connection_status: "connected",
  last_health_check_at: "2026-12-09T05:00:00Z",
  last_successful_health_check_at: "2026-12-09T05:00:00Z",
  last_error_code: null,
  last_error_message_safe: null,
  capability_statement: {
    fhir_version: "4.0.1",
    software_name: "HAPI FHIR Server",
    software_version: "7.4.0",
    status: "active",
    instantiates: ["http://hl7.org/fhir/us/core/ImplementationGuide/hl7.fhir.us.core"],
    system_interactions: ["transaction"],
    resources: [
      {
        type: "Patient",
        interactions: ["read", "update"],
        search_params: ["_id"],
        operations: [],
        profiles: [],
      },
    ],
  },
  capability_checked_at: "2026-12-09T05:00:00Z",
  is_active: true,
  created_at: "2026-12-09T04:00:00Z",
  updated_at: "2026-12-09T05:00:00Z",
};

describe("External FHIR Integrations dashboard", () => {
  it("renders local sandbox labels, capability discovery, and queues explicit outbound transfer", async () => {
    document.cookie = "labsense_csrf_token=test-csrf-token; path=/";
    let transfersList: Array<Record<string, unknown>> = [];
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
      if (url.endsWith(`/api/v1/organizations/${ORG_MEMBERSHIP.id}/integrations`)) {
        return new Response(
          JSON.stringify({
            items: [SANDBOX_INTEGRATION],
            inbound_fhir_writes_enabled: false,
            production_interoperability_active: false,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/integrations/transfers")) {
        return new Response(JSON.stringify({ items: transfersList, total: transfersList.length }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith(`/integrations/${SANDBOX_INTEGRATION.id}/discover`)) {
        return new Response(JSON.stringify(SANDBOX_INTEGRATION), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/transfers") && init?.method === "POST") {
        const createdJob = {
          id: "44444444-4444-4444-8444-444444444444",
          transfer_identifier: "LAB-TX-20261209-9999",
          integration_id: SANDBOX_INTEGRATION.id,
          organization_id: ORG_MEMBERSHIP.id,
          patient_id: "55555555-5555-4555-8555-555555555555",
          requested_by_user_id: DOCTOR_USER.id,
          requested_by_role: "doctor",
          purpose: "clinical_review",
          resource_type: "Bundle",
          target_resource_id: null,
          bundle_type: "transaction",
          status: "queued",
          celery_task_id: "task-123",
          attempt_count: 0,
          max_retries: 3,
          remote_status_code: null,
          remote_location: null,
          last_error_category: null,
          last_error_message_safe: null,
          started_at: null,
          completed_at: null,
          queued_at: "2026-12-09T05:10:00Z",
        };
        transfersList = [createdJob];
        return new Response(JSON.stringify(createdJob), {
          status: 202,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("{}", { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <TenantProvider>
        <IntegrationsPage />
      </TenantProvider>,
    );

    expect(await screen.findByText("Isolated Local SMART + HAPI Sandbox")).toBeInTheDocument();
    expect(screen.getAllByText("Local Sandbox").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("HAPI FHIR Server 7.4.0")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Test Connection & Discover/i }));
    await waitFor(() => {
      expect(screen.getByText(/CapabilityStatement discovered/i)).toBeInTheDocument();
    });

    const patientInput = screen.getByPlaceholderText("00000000-0000-0000-0000-000000000000");
    fireEvent.change(patientInput, {
      target: { value: "55555555-5555-4555-8555-555555555555" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Queue Outbound Transfer/i }));

    await waitFor(() => {
      expect(screen.getAllByText(/LAB-TX-20261209-9999/i).length).toBeGreaterThanOrEqual(1);
    });
  });

  it("scrubs OAuth code and state from callback URL and displays safe status", async () => {
    mockSearchParams = "code=auth-code-secret-999&state=csrf-state-1234567890abcdef";
    window.history.replaceState(null, "", "/integrations/callback?code=auth-code-secret-999&state=csrf-state-1234567890abcdef");
    window.sessionStorage.setItem(
      SMART_PENDING_STORAGE_KEY,
      JSON.stringify({
        organizationId: ORG_MEMBERSHIP.id,
        integrationId: SANDBOX_INTEGRATION.id,
      }),
    );
    document.cookie = "labsense_csrf_token=test-csrf-token; path=/";
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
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
      if (url.endsWith(`/integrations/${SANDBOX_INTEGRATION.id}/smart/callback`)) {
        return new Response(JSON.stringify(SANDBOX_INTEGRATION), {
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
    expect(window.location.search).toBe("");
    mockSearchParams = "";
  });
});
