import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import DashboardPage from "@/app/page";
import PatientsPage from "@/app/patients/page";
import LoginPage from "@/app/login/page";
import { Header } from "@/components/layout/Header";
import { TenantProvider } from "@/components/providers/TenantContext";
import { fetchCurrentUser, resetClientAuthState } from "@/lib/api";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/",
}));

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const SYNTHETIC_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "synth.user@example.org",
  full_name: "Synthetic Test User",
  role: "patient",
  is_active: true,
  created_at: "2026-12-07T10:00:00Z",
  last_login_at: "2026-12-07T10:00:00Z",
};

describe("LabSense Dashboard", () => {
  it("renders synthetic demonstration disclaimer and all key metrics", () => {
    render(<DashboardPage />);

    expect(screen.getByText(/Synthetic Data Only/i)).toBeInTheDocument();
    expect(screen.getByText("Demonstration Patients")).toBeInTheDocument();
    expect(screen.getByText("Medical Reports Processed")).toBeInTheDocument();
    expect(screen.getByText("Reports Awaiting Review")).toBeInTheDocument();
    expect(screen.getByText("Data Quality Alerts")).toBeInTheDocument();
    expect(screen.getByText("Recent Activity")).toBeInTheDocument();
  });

  it("allows switching synthetic lab analytics parameter tabs", () => {
    render(<DashboardPage />);

    const glucoseTab = screen.getByRole("tab", { name: "GLU_FAST" });
    fireEvent.click(glucoseTab);

    expect(
      screen.getByText("Fasting Plasma Glucose (Synthetic Trend)"),
    ).toBeInTheDocument();
  });
});

const SYNTHETIC_ORGS = [
  {
    id: "22222222-2222-2222-2222-222222222222",
    name: "Synthetic Diagnostic Lab",
    organization_type: "diagnostic_lab",
    registration_identifier: "SYNTH-LAB-1",
    status: "active",
    created_at: "2026-12-07T10:00:00Z",
    updated_at: "2026-12-07T10:00:00Z",
    membership_role: "doctor",
    membership_status: "active",
  },
  {
    id: "33333333-3333-3333-3333-333333333333",
    name: "Synthetic General Clinic",
    organization_type: "clinic",
    registration_identifier: "SYNTH-CLINIC-2",
    status: "active",
    created_at: "2026-12-07T10:00:00Z",
    updated_at: "2026-12-07T10:00:00Z",
    membership_role: "org_admin",
    membership_status: "active",
  },
];

describe("LabSense Header Organization Context", () => {
  it("renders organization selector when authenticated with backend organizations", async () => {
    document.cookie = "labsense_csrf_token=csrf-header-test; path=/";
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/health")) {
        return Promise.resolve(
          new Response(JSON.stringify({ status: "ok", database: "connected" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          }),
        );
      }
      if (url.endsWith("/api/v1/auth/refresh")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              access_token: "jwt-header-1",
              token_type: "bearer",
              expires_in: 900,
              csrf_token: "csrf-header-2",
              user: SYNTHETIC_USER,
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
        );
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return Promise.resolve(
          new Response(JSON.stringify(SYNTHETIC_USER), {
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
      return Promise.resolve(new Response("{}", { status: 404 }));
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <TenantProvider>
        <Header
          title="Dashboard Overview"
          subtitle="Synthetic overview"
          onOpenMobileMenu={vi.fn()}
        />
      </TenantProvider>,
    );

    await waitFor(() => {
      expect(screen.getByLabelText("Active organization")).toBeInTheDocument();
    });

    const selector = screen.getByLabelText("Active organization") as HTMLSelectElement;
    expect(selector.value).toBe("22222222-2222-2222-2222-222222222222");
    expect(screen.getByText("Doctor")).toBeInTheDocument();

    fireEvent.change(selector, {
      target: { value: "33333333-3333-3333-3333-333333333333" },
    });
    expect(selector.value).toBe("33333333-3333-3333-3333-333333333333");
    expect(screen.getByText("Org Admin")).toBeInTheDocument();
  });
});

describe("LabSense Patients Page", () => {
  it("filters synthetic patient records by query and consent status", () => {
    render(<PatientsPage />);

    expect(screen.getByText("Demo Patient A. Sharma")).toBeInTheDocument();
    expect(
      screen.getByText(/Viewing synthetic demonstration data only/i),
    ).toBeInTheDocument();

    const searchInput = screen.getByLabelText("Filter synthetic patients");
    fireEvent.change(searchInput, { target: { value: "SYNTH-10046" } });

    expect(screen.getByText("Demo Patient S. Kulkarni")).toBeInTheDocument();
    expect(screen.queryByText("Demo Patient A. Sharma")).not.toBeInTheDocument();
  });
});

describe("LabSense Login & Cookie Auth Flows", () => {
  it("renders empty email and password fields and checks csrf state when unauthenticated", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(JSON.stringify({ csrf_token: "csrf-init-1", has_refresh_cookie: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<LoginPage />);

    await waitFor(() => {
      expect(screen.getByLabelText("Email Address")).toBeInTheDocument();
    });

    const emailInput = screen.getByLabelText("Email Address") as HTMLInputElement;
    const passwordInput = screen.getByLabelText("Password") as HTMLInputElement;

    expect(emailInput).toBeEnabled();
    expect(passwordInput).toBeEnabled();
    expect(emailInput.value).toBe("");
    expect(passwordInput.value).toBe("");
  });

  it("validates email and password before calling backend login", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(JSON.stringify({ csrf_token: "csrf-init-2", has_refresh_cookie: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<LoginPage />);
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign In" })).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Sign In" }));

    expect(screen.getByText("Email address is required.")).toBeInTheDocument();
    expect(screen.getByText("Password is required.")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("logs in via credentials:include without writing sessionStorage and refreshes + logs out", async () => {
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem");

    const fetchMock = vi
      .fn()
      // Initial mount CSRF probe
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ csrf_token: "csrf-init", has_refresh_cookie: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      // Login
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "jwt-access-1",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "csrf-login-1",
            user: SYNTHETIC_USER,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      // /auth/me verification
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SYNTHETIC_USER), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      // /organizations fetch after login
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SYNTHETIC_ORGS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      // Refresh Session button -> POST /auth/refresh
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "jwt-access-2",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "csrf-rotated-2",
            user: SYNTHETIC_USER,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      // /auth/me after refresh
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SYNTHETIC_USER), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      // /organizations after refresh
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SYNTHETIC_ORGS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      // Sign Out button -> POST /auth/logout
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ message: "Successfully logged out." }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );

    vi.stubGlobal("fetch", fetchMock);

    render(<LoginPage />);
    await waitFor(() => {
      expect(screen.getByLabelText("Email Address")).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText("Email Address"), {
      target: { value: "synth.user@example.org" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "SynthPassword123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }));

    await waitFor(() => {
      expect(screen.getByText("Synthetic Test User")).toBeInTheDocument();
    });

    // No tokens exposed in UI or persisted to sessionStorage/localStorage.
    expect(setItemSpy).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toContain("jwt-access-1");

    // Verify refresh attaches X-CSRF-Token & credentials: include.
    fireEvent.click(screen.getByRole("button", { name: "Refresh Session" }));
    await waitFor(() => {
      expect(
        screen.getByText("HttpOnly refresh cookie rotated and new JWT access token verified."),
      ).toBeInTheDocument();
    });
    const refreshCall = fetchMock.mock.calls[4];
    expect(refreshCall?.[0]).toContain("/api/v1/auth/refresh");
    expect(refreshCall?.[1]?.credentials).toBe("include");
    expect((refreshCall?.[1]?.headers as Record<string, string>)["X-CSRF-Token"]).toBe(
      "csrf-login-1",
    );

    // Verify logout calls /auth/logout with X-CSRF-Token and clears session UI.
    fireEvent.click(screen.getByRole("button", { name: "Sign Out" }));
    await waitFor(() => {
      expect(screen.getByText("Session signed out and revoked.")).toBeInTheDocument();
    });
    const logoutCall = fetchMock.mock.calls[7];
    expect(logoutCall?.[0]).toContain("/api/v1/auth/logout");
    expect((logoutCall?.[1]?.headers as Record<string, string>)["X-CSRF-Token"]).toBe(
      "csrf-rotated-2",
    );
  });

  it("restores authenticated session after page refresh using HttpOnly refresh cookie", async () => {
    document.cookie = "labsense_csrf_token=csrf-persisted-cookie; path=/";

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "jwt-restored-1",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "csrf-rotated-after-reload",
            user: SYNTHETIC_USER,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SYNTHETIC_USER), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SYNTHETIC_ORGS), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<LoginPage />);

    await waitFor(() => {
      expect(screen.getByText("Synthetic Test User")).toBeInTheDocument();
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(fetchMock.mock.calls[0]?.[0]).toContain("/api/v1/auth/refresh");
  });

  it("clears expired session cleanly when refresh returns 401 on page reload", async () => {
    document.cookie = "labsense_csrf_token=csrf-stale; path=/";

    const fetchMock = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          error: { code: "invalid_refresh_token", message: "Invalid or expired refresh token." },
        }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    render(<LoginPage />);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sign In" })).toBeInTheDocument();
    });
    expect(screen.queryByText("Synthetic Test User")).not.toBeInTheDocument();
  });

  it("automatically refreshes expired access token once on 401 from /auth/me", async () => {
    document.cookie = "labsense_csrf_token=csrf-active; path=/";

    const fetchMock = vi
      .fn()
      // Login sets short-lived access token in memory
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "jwt-short-lived",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "csrf-active",
            user: SYNTHETIC_USER,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      // /auth/me returns 401 expired
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ error: { code: "token_expired", message: "Access token has expired." } }),
          { status: 401, headers: { "Content-Type": "application/json" } },
        ),
      )
      // Automatic refresh rotates cookie
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: "jwt-fresh-after-401",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "csrf-fresh",
            user: SYNTHETIC_USER,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      // Retried /auth/me succeeds
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SYNTHETIC_USER), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    const { loginWithPassword } = await import("@/lib/api");
    await loginWithPassword("synth.user@example.org", "SynthPassword123!");
    const verified = await fetchCurrentUser();

    expect(verified.email).toBe("synth.user@example.org");
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("displays backend error message when authentication fails", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ csrf_token: "csrf-init-3", has_refresh_cookie: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            error: {
              code: "invalid_credentials",
              message: "Invalid email or password.",
            },
          }),
          { status: 401, headers: { "Content-Type": "application/json" } },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    render(<LoginPage />);
    await waitFor(() => {
      expect(screen.getByLabelText("Email Address")).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText("Email Address"), {
      target: { value: "synth.user@example.org" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "WrongPassword123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent("Invalid email or password.");
    });
  });
});
