import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import PatientProfilePage from "@/app/patients/profile/page";
import InvitationsPage from "@/app/invitations/page";
import AcceptInvitationPage from "@/app/invitations/accept/page";
import { TenantProvider } from "@/components/providers/TenantContext";
import { resetClientAuthState } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/patients/profile",
  useSearchParams: () => new URLSearchParams(""),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const SYNTHETIC_PATIENT_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "synth.patient@example.org",
  full_name: "Synthetic Patient",
  role: "patient",
  is_active: true,
  created_at: "2026-12-07T10:00:00Z",
  last_login_at: "2026-12-07T10:00:00Z",
};

const SYNTHETIC_PROFILE = {
  id: "44444444-4444-4444-4444-444444444444",
  user_id: "11111111-1111-1111-1111-111111111111",
  mrn: "LS-PAT-SYNTH001",
  full_name: "Synthetic Patient",
  date_of_birth: "1992-05-10",
  gender: "Female",
  phone_number: "+919800000101",
  email: "synth.patient@example.org",
  blood_group: "O+",
  address: "10 Synthetic Rd",
  city: "Bengaluru",
  state: "Karnataka",
  postal_code: "560001",
  country: "India",
  emergency_contact_name: "Synthetic Contact",
  emergency_contact_phone: "+919800000102",
  is_synthetic: true,
  created_at: "2026-12-07T10:00:00Z",
  updated_at: "2026-12-07T10:00:00Z",
};

const SYNTHETIC_DOCTOR_USER = {
  id: "55555555-5555-5555-5555-555555555555",
  email: "synth.doctor@example.org",
  full_name: "Dr. Synthetic",
  role: "doctor",
  is_active: true,
  created_at: "2026-12-07T10:00:00Z",
  last_login_at: "2026-12-07T10:00:00Z",
};

const SYNTHETIC_ORGS = [
  {
    id: "22222222-2222-2222-2222-222222222222",
    name: "Synthetic Lab Alpha",
    organization_type: "diagnostic_lab",
    registration_identifier: "SYNTH-LAB-1",
    status: "active",
    created_at: "2026-12-07T10:00:00Z",
    updated_at: "2026-12-07T10:00:00Z",
    membership_role: "doctor",
    membership_status: "active",
  },
];

describe("Patient Profile Page", () => {
  it("loads profile, validates inputs, and submits updates", async () => {
    document.cookie = "labsense_csrf_token=csrf-prof; path=/";
    let putCalled = false;

    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/refresh")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              access_token: "jwt-prof-1",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-prof-2",
              user: SYNTHETIC_PATIENT_USER,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return Promise.resolve(
          new Response(JSON.stringify(SYNTHETIC_PATIENT_USER), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/api/v1/organizations")) {
        return Promise.resolve(
          new Response(JSON.stringify([]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/api/v1/patients/me") && (!init?.method || init.method === "GET")) {
        return Promise.resolve(
          new Response(JSON.stringify(SYNTHETIC_PROFILE), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/api/v1/patients/me") && init?.method === "PUT") {
        putCalled = true;
        return Promise.resolve(
          new Response(JSON.stringify({ ...SYNTHETIC_PROFILE, city: "Mysuru" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      return Promise.resolve(new Response("{}", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <TenantProvider>
        <PatientProfilePage />
      </TenantProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("LS-PAT-SYNTH001")).toBeInTheDocument();
    });

    // Validation blocks bad phone without calling PUT.
    fireEvent.change(screen.getByLabelText("Phone Number"), { target: { value: "12" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Profile" }));

    expect(
      screen.getByText("Phone number must contain 7 to 15 digits (optional '+' prefix)."),
    ).toBeInTheDocument();
    expect(putCalled).toBe(false);

    // Valid update submits PUT /patients/me.
    fireEvent.change(screen.getByLabelText("Phone Number"), {
      target: { value: "+919800000101" },
    });
    fireEvent.change(screen.getByLabelText("City"), { target: { value: "Mysuru" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Profile" }));

    await waitFor(() => {
      expect(screen.getByText("Patient profile updated securely.")).toBeInTheDocument();
    });
    expect(putCalled).toBe(true);
  });
});

describe("Invitations & Acceptance Pages", () => {
  it("lists pending, accepted, expired, and revoked invitations for org staff", async () => {
    document.cookie = "labsense_csrf_token=csrf-inv; path=/";
    const invitations = [
      {
        id: "inv-1",
        organization_id: SYNTHETIC_ORGS[0]!.id,
        delivery_channel: "email",
        invited_email: "pending@example.org",
        invited_phone: null,
        external_patient_reference: "REF-1",
        status: "pending",
        expires_at: "2026-12-10T10:00:00Z",
        accepted_at: null,
        revoked_at: null,
        revocation_reason: null,
        created_at: "2026-12-07T10:00:00Z",
        updated_at: "2026-12-07T10:00:00Z",
      },
      {
        id: "inv-2",
        organization_id: SYNTHETIC_ORGS[0]!.id,
        delivery_channel: "email",
        invited_email: "expired@example.org",
        invited_phone: null,
        external_patient_reference: null,
        status: "expired",
        expires_at: "2026-12-01T10:00:00Z",
        accepted_at: null,
        revoked_at: null,
        revocation_reason: null,
        created_at: "2026-11-30T10:00:00Z",
        updated_at: "2026-12-01T10:00:00Z",
      },
      {
        id: "inv-3",
        organization_id: SYNTHETIC_ORGS[0]!.id,
        delivery_channel: "sms",
        invited_email: null,
        invited_phone: "+919800000999",
        external_patient_reference: null,
        status: "revoked",
        expires_at: "2026-12-10T10:00:00Z",
        accepted_at: null,
        revoked_at: "2026-12-07T11:00:00Z",
        revocation_reason: "Cancelled",
        created_at: "2026-12-07T10:00:00Z",
        updated_at: "2026-12-07T11:00:00Z",
      },
    ];

    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/refresh")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              access_token: "jwt-doc-1",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-inv-2",
              user: SYNTHETIC_DOCTOR_USER,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return Promise.resolve(
          new Response(JSON.stringify(SYNTHETIC_DOCTOR_USER), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/api/v1/organizations")) {
        return Promise.resolve(
          new Response(JSON.stringify(SYNTHETIC_ORGS), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.includes("/patient-invitations")) {
        return Promise.resolve(
          new Response(JSON.stringify(invitations), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/api/v1/dev/invitation-mailbox")) {
        return Promise.resolve(new Response("[]", { status: 200 }));
      }
      return Promise.resolve(new Response("{}", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <TenantProvider>
        <InvitationsPage />
      </TenantProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("pending@example.org")).toBeInTheDocument();
    });
    expect(screen.getByText("expired@example.org")).toBeInTheDocument();
    expect(screen.getByText("+919800000999")).toBeInTheDocument();
    expect(screen.getByText("pending")).toBeInTheDocument();
    expect(screen.getByText("expired")).toBeInTheDocument();
    expect(screen.getByText("revoked")).toBeInTheDocument();
  });

  it("accepts a valid invitation for an authenticated patient and highlights no auto-consent", async () => {
    document.cookie = "labsense_csrf_token=csrf-acc; path=/";
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/refresh")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              access_token: "jwt-acc-1",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-acc-2",
              user: SYNTHETIC_PATIENT_USER,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return Promise.resolve(
          new Response(JSON.stringify(SYNTHETIC_PATIENT_USER), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/api/v1/organizations")) {
        return Promise.resolve(
          new Response(JSON.stringify([]), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/api/v1/patient-invitations/accept") && init?.method === "POST") {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              organization_id: SYNTHETIC_ORGS[0]!.id,
              organization_name: "Synthetic Lab Alpha",
              patient_id: SYNTHETIC_PROFILE.id,
              external_patient_reference: "ALPHA-1",
              consent_granted: false,
              message:
                "Invitation accepted and organization link created. Explicit patient consent is still required before clinical data access.",
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      return Promise.resolve(new Response("{}", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <TenantProvider>
        <AcceptInvitationPage />
      </TenantProvider>,
    );

    await waitFor(() => {
      expect(screen.getByLabelText("Invitation Token")).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText("Invitation Token"), {
      target: { value: "valid-invitation-token-1234567890" },
    });
    fireEvent.change(screen.getByLabelText("Channel Verification Code"), {
      target: { value: "ABCD2345" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Verify & Accept Invitation/i }));

    await waitFor(() => {
      expect(screen.getByText("Joined Synthetic Lab Alpha")).toBeInTheDocument();
    });
    expect(
      screen.getByText(/Explicit patient consent is still required before clinical data access/i),
    ).toBeInTheDocument();
  });
});
