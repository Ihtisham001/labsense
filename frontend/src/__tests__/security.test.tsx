import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SettingsPage from "@/app/settings/page";
import LoginPage from "@/app/login/page";

const mockSetAuthenticatedContext = vi.fn();
const mockSetActiveOrganizationId = vi.fn();
const mockTenantState = {
  user: {
    id: "user-1",
    email: "patient.sec@example.org",
    full_name: "Security Patient",
    role: "patient" as const,
    is_active: true,
    email_verified: false,
    mfa_enabled: false,
    created_at: "2026-12-08T00:00:00Z",
    last_login_at: null,
  },
  organizations: [],
  activeOrganizationId: null,
  activeOrganization: null,
  isLoading: false,
  setAuthenticatedContext: mockSetAuthenticatedContext,
  setActiveOrganizationId: mockSetActiveOrganizationId,
  refreshOrganizations: vi.fn(),
};

vi.mock("@/components/providers/TenantContext", () => ({
  useTenantContext: () => mockTenantState,
}));

vi.mock("@/hooks/useBackendHealth", () => ({
  useBackendHealth: () => ({ status: "ok", database: "connected", version: "0.1.0" }),
}));

const mockApi = vi.hoisted(() => ({
  getApiBaseUrl: () => "http://localhost:8000",
  fetchSystemInfo: vi.fn(),
  fetchMfaStatus: vi.fn(),
  fetchActiveSessions: vi.fn(),
  startMfaEnrollment: vi.fn(),
  confirmMfaEnrollment: vi.fn(),
  disableMfaAccount: vi.fn(),
  regenerateMfaRecoveryCodes: vi.fn(),
  requestEmailVerification: vi.fn(),
  confirmEmailVerification: vi.fn(),
  revokeOtherSessions: vi.fn(),
  revokeSessionById: vi.fn(),
  fetchCurrentUser: vi.fn(),
  fetchMyOrganizations: vi.fn(),
  loginWithPassword: vi.fn(),
  registerAccount: vi.fn(),
  verifyMfaChallenge: vi.fn(),
  requestPasswordReset: vi.fn(),
  confirmPasswordReset: vi.fn(),
  refreshAuthSession: vi.fn(),
  logoutAuthSession: vi.fn(),
  resetClientAuthState: vi.fn(),
  restoreAuthenticatedSession: vi.fn(),
  ApiRequestError: class extends Error {
    status: number;
    code: string;
    details?: unknown[];
    constructor(msg: string, opts: { status: number; code: string }) {
      super(msg);
      this.status = opts.status;
      this.code = opts.code;
    }
  },
}));

vi.mock("@/lib/api", () => mockApi);

describe("Milestone 06A.2 Security Settings & Recovery UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockApi.fetchSystemInfo.mockResolvedValue({
      api_version: "v1",
      service: "LabSense",
      environment: "development",
      authentication_status: "jwt_argon2_active",
      clinical_disclaimer: "Non-diagnostic",
      synthetic_data_only: true,
      database: "connected",
      malware_scanner_active: false,
      malware_scanner_status: "disabled_dev",
    });
    mockApi.fetchMfaStatus.mockResolvedValue({
      mfa_enabled: false,
      mfa_enrolled_at: null,
      unused_recovery_codes_count: 0,
    });
    mockApi.fetchActiveSessions.mockResolvedValue({
      total: 2,
      items: [
        {
          session_id: "11111111-1111-1111-1111-111111111111",
          created_at: "2026-12-08T00:00:00Z",
          expires_at: "2026-12-15T00:00:00Z",
          is_current: true,
        },
        {
          session_id: "22222222-2222-2222-2222-222222222222",
          created_at: "2026-12-08T00:00:00Z",
          expires_at: "2026-12-15T00:00:00Z",
          is_current: false,
        },
      ],
    });
  });

  it("renders honest scanner status, MFA enrollment with recovery codes, and session revocation on /settings", async () => {
    mockApi.startMfaEnrollment.mockResolvedValue({
      secret: "JBSWY3DPEHPK3PXP",
      otpauth_uri: "otpauth://totp/LabSense:patient@example.org?secret=JBSWY3DPEHPK3PXP",
      issuer: "LabSense",
      mfa_enabled: false,
    });
    mockApi.confirmMfaEnrollment.mockResolvedValue({
      mfa_enabled: true,
      recovery_codes: ["ABCD-1234", "EFGH-5678"],
      message: "MFA active",
    });
    mockApi.revokeSessionById.mockResolvedValue({
      revoked_count: 1,
      message: "Session revoked.",
    });

    render(<SettingsPage />);

    expect(await screen.findByText(/Inactive \(disabled_dev\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Unverified/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Enroll Authenticator App/i }));
    expect(await screen.findByText("JBSWY3DPEHPK3PXP")).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText(/Enter 6-digit authenticator code/i), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Confirm MFA/i }));

    expect(await screen.findByText("ABCD-1234")).toBeInTheDocument();
    expect(screen.getByText("EFGH-5678")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^Revoke$/i }));
    await waitFor(() =>
      expect(mockApi.revokeSessionById).toHaveBeenCalledWith(
        "22222222-2222-2222-2222-222222222222",
      ),
    );
  });

  it("supports password recovery workflow cleanly on /login", async () => {
    mockApi.restoreAuthenticatedSession.mockResolvedValue(null);
    mockApi.requestPasswordReset.mockResolvedValue({
      message: "If an account matches that address, password recovery instructions have been sent.",
    });
    mockApi.confirmPasswordReset.mockResolvedValue({
      message: "Password updated and all active sessions have been revoked.",
    });

    render(<LoginPage />);

    const forgotBtn = await screen.findByRole("button", { name: /Forgot password\?/i });
    fireEvent.click(forgotBtn);

    fireEvent.change(screen.getByPlaceholderText(/Account email address/i), {
      target: { value: "patient.sec@example.org" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Send Token/i }));
    await waitFor(() =>
      expect(mockApi.requestPasswordReset).toHaveBeenCalledWith("patient.sec@example.org"),
    );

    fireEvent.change(screen.getByPlaceholderText(/Paste single-use password reset token/i), {
      target: { value: "valid-single-use-reset-token-123456" },
    });
    fireEvent.change(screen.getByPlaceholderText(/New password/i), {
      target: { value: "RotatedStrongPass!789" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Confirm Password Reset/i }));
    expect(
      await screen.findByText(/Password updated and all active sessions have been revoked/i),
    ).toBeInTheDocument();
  });
});
