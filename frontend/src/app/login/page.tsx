"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import {
  AlertCircle,
  ArrowRight,
  Building2,
  CheckCircle2,
  Eye,
  EyeOff,
  FlaskConical,
  Loader2,
  Lock,
  LogOut,
  RefreshCw,
  ShieldCheck,
  UserCheck,
} from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import {
  ApiRequestError,
  confirmEmailVerification,
  confirmPasswordReset,
  fetchCurrentUser,
  fetchMyOrganizations,
  loginWithPassword,
  logoutAuthSession,
  refreshAuthSession,
  registerAccount,
  requestEmailVerification,
  requestPasswordReset,
  resetClientAuthState,
  restoreAuthenticatedSession,
  verifyMfaChallenge,
} from "@/lib/api";
import type { AuthUser, OrganizationRole, UserOrganization, UserRole } from "@/types/labsense";

type AuthMode = "login" | "register";

const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

const ROLE_LABELS: Record<UserRole, string> = {
  admin: "Administrator",
  laboratory_staff: "Laboratory Staff",
  doctor: "Doctor",
  patient: "Patient",
};

const ORG_ROLE_LABELS: Record<OrganizationRole, string> = {
  org_admin: "Org Admin",
  doctor: "Doctor",
  laboratory_staff: "Lab Staff",
  viewer: "Viewer",
};

interface ActiveSession {
  user: AuthUser;
  organizations: UserOrganization[];
  expiresInSeconds?: number;
}

function validatePasswordPolicy(password: string): string | null {
  if (password.length < 12 || password.length > 128) {
    return "Password must be between 12 and 128 characters.";
  }
  if (!/[A-Z]/.test(password) || !/[a-z]/.test(password) || !/\d/.test(password)) {
    return "Password must include at least one uppercase letter, one lowercase letter, and one digit.";
  }
  return null;
}

export default function LoginPage() {
  const { activeOrganizationId, setActiveOrganizationId, setAuthenticatedContext } =
    useTenantContext();
  const [mode, setMode] = useState<AuthMode>("login");
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);

  const [isSubmitting, setIsSubmitting] = useState(false);
  const [isRestoringSession, setIsRestoringSession] = useState(true);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [session, setSession] = useState<ActiveSession | null>(null);
  const [mfaChallengeToken, setMfaChallengeToken] = useState<string | null>(null);
  const [mfaCode, setMfaCode] = useState("");
  const [recoveryPanel, setRecoveryPanel] = useState<"none" | "reset" | "verify">(() => {
    if (typeof window === "undefined") return "none";
    const params = new URLSearchParams(window.location.search);
    if (params.get("verify_token")) return "verify";
    if (params.get("reset_token")) return "reset";
    return "none";
  });
  const [recoveryEmail, setRecoveryEmail] = useState("");
  const [recoveryToken, setRecoveryToken] = useState(() => {
    if (typeof window === "undefined") return "";
    const params = new URLSearchParams(window.location.search);
    return params.get("verify_token") || params.get("reset_token") || "";
  });
  const [recoveryNewPassword, setRecoveryNewPassword] = useState("");

  useEffect(() => {
    if (typeof window === "undefined") return;
    const params = new URLSearchParams(window.location.search);
    if (params.get("verify_token") || params.get("reset_token")) {
      window.history.replaceState({}, "", window.location.pathname);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();

    async function restoreSessionFromCookie() {
      try {
        const restored = await restoreAuthenticatedSession(controller.signal);
        if (restored) {
          const orgs = await fetchMyOrganizations(controller.signal).catch(() => []);
          setAuthenticatedContext(restored.user, orgs);
          setSession({
            user: restored.user,
            organizations: orgs,
            expiresInSeconds: restored.expiresInSeconds,
          });
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        resetClientAuthState();
        setAuthenticatedContext(null);
      } finally {
        setIsRestoringSession(false);
      }
    }

    void restoreSessionFromCookie();
    return () => controller.abort();
  }, [setAuthenticatedContext]);

  const switchMode = (nextMode: AuthMode) => {
    setMode(nextMode);
    setErrorMessage(null);
    setFieldErrors({});
    setStatusMessage(null);
    setPassword("");
  };

  const validateForm = (): boolean => {
    const errors: Record<string, string> = {};
    const normalizedEmail = email.trim();

    if (!normalizedEmail) {
      errors.email = "Email address is required.";
    } else if (!EMAIL_REGEX.test(normalizedEmail)) {
      errors.email = "Enter a valid email address.";
    }

    if (mode === "register") {
      const cleanedName = fullName.trim();
      if (cleanedName.length < 2) {
        errors.fullName = "Full name must contain at least 2 characters.";
      }
      const passwordPolicyError = validatePasswordPolicy(password);
      if (passwordPolicyError) {
        errors.password = passwordPolicyError;
      }
    } else if (!password) {
      errors.password = "Password is required.";
    }

    setFieldErrors(errors);
    return Object.keys(errors).length === 0;
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setErrorMessage(null);
    setStatusMessage(null);

    if (!validateForm()) {
      return;
    }

    setIsSubmitting(true);
    try {
      const normalizedEmail = email.trim().toLowerCase();
      const issued =
        mode === "login"
          ? await loginWithPassword(normalizedEmail, password)
          : await registerAccount({
              email: normalizedEmail,
              full_name: fullName.trim(),
              password,
            });

      if ("mfa_required" in issued && issued.mfa_required) {
        setMfaChallengeToken(issued.mfa_challenge_token);
        setPassword("");
        setStatusMessage("Enter your 6-digit authenticator code or a single-use recovery code.");
        return;
      }

      if (!("access_token" in issued)) {
        setPassword("");
        setRecoveryPanel("verify");
        setStatusMessage("message" in issued ? issued.message : "Verification required.");
        return;
      }

      const verifiedUser = await fetchCurrentUser();
      const orgs = await fetchMyOrganizations().catch(() => []);
      setAuthenticatedContext(verifiedUser, orgs);
      setSession({
        user: verifiedUser,
        organizations: orgs,
        expiresInSeconds: issued.expires_in,
      });
      setPassword("");
      setStatusMessage(
        mode === "login"
          ? "Authenticated and verified against the backend session endpoint."
          : "Account created and verified against the backend session endpoint.",
      );
    } catch (err) {
      resetClientAuthState();
      setSession(null);
      if (err instanceof ApiRequestError) {
        setErrorMessage(err.message);
        if (err.details?.length) {
          const mapped: Record<string, string> = {};
          for (const detail of err.details) {
            const key = detail.field.replace(/^body\./, "");
            if (key === "full_name") {
              mapped.fullName = detail.message;
            } else {
              mapped[key] = detail.message;
            }
          }
          setFieldErrors(mapped);
        }
      } else {
        setErrorMessage("Authentication failed due to an unexpected error.");
      }
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleMfaSubmit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!mfaChallengeToken || !mfaCode.trim()) return;
    setErrorMessage(null);
    setStatusMessage(null);
    setIsSubmitting(true);
    try {
      const issued = await verifyMfaChallenge(mfaChallengeToken, mfaCode.trim());
      const verifiedUser = await fetchCurrentUser();
      const orgs = await fetchMyOrganizations().catch(() => []);
      setAuthenticatedContext(verifiedUser, orgs);
      setSession({
        user: verifiedUser,
        organizations: orgs,
        expiresInSeconds: issued.expires_in,
      });
      setMfaChallengeToken(null);
      setMfaCode("");
      setStatusMessage("Two-factor authentication verified and session established.");
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Two-factor authentication verification failed.",
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleRequestRecoveryOrVerify = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!recoveryEmail.trim()) return;
    setErrorMessage(null);
    setStatusMessage(null);
    setIsSubmitting(true);
    try {
      const res =
        recoveryPanel === "reset"
          ? await requestPasswordReset(recoveryEmail.trim().toLowerCase())
          : await requestEmailVerification(recoveryEmail.trim().toLowerCase());
      setStatusMessage(res.message);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Could not process request.",
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleConfirmRecoveryOrVerify = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!recoveryToken.trim()) return;
    setErrorMessage(null);
    setStatusMessage(null);
    setIsSubmitting(true);
    try {
      if (recoveryPanel === "reset") {
        const res = await confirmPasswordReset(recoveryToken.trim(), recoveryNewPassword);
        setRecoveryToken("");
        setRecoveryNewPassword("");
        setRecoveryPanel("none");
        resetClientAuthState();
        setAuthenticatedContext(null);
        setSession(null);
        setStatusMessage(res.message);
      } else {
        const res = await confirmEmailVerification(recoveryToken.trim());
        setRecoveryToken("");
        setRecoveryPanel("none");
        setStatusMessage(res.message);
      }
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Invalid or expired security token.",
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleRefreshToken = async () => {
    if (!session) return;
    setIsRefreshing(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const rotated = await refreshAuthSession();
      const verifiedUser = await fetchCurrentUser();
      const orgs = await fetchMyOrganizations().catch(() => []);
      setAuthenticatedContext(verifiedUser, orgs);
      setSession({
        user: verifiedUser,
        organizations: orgs,
        expiresInSeconds: rotated.expires_in,
      });
      setStatusMessage("HttpOnly refresh cookie rotated and new JWT access token verified.");
    } catch (err) {
      resetClientAuthState();
      setAuthenticatedContext(null);
      setSession(null);
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Session refresh failed. Please sign in again.",
      );
    } finally {
      setIsRefreshing(false);
    }
  };

  const handleSignOut = async () => {
    if (!session) return;
    setIsSubmitting(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await logoutAuthSession();
    } catch {
      resetClientAuthState();
    } finally {
      setAuthenticatedContext(null);
      setSession(null);
      setIsSubmitting(false);
      setStatusMessage("Session signed out and revoked.");
    }
  };

  return (
    <div className="flex min-h-screen flex-col justify-center bg-slate-50 px-4 py-10 sm:px-6 lg:px-8">
      <div className="mx-auto w-full max-w-md space-y-6">
        <div className="text-center">
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl bg-blue-600 text-white shadow-xs">
            <FlaskConical className="h-6 w-6" aria-hidden="true" />
          </div>
          <h1 className="mt-4 text-2xl font-semibold tracking-tight text-slate-900">
            LabSense Authentication
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Intelligent Patient Records &amp; Laboratory Analytics
          </p>
        </div>

        <Card className="p-6 sm:p-8">
          <div className="mb-5 flex items-start gap-2.5 rounded-lg border border-teal-200 bg-teal-50/80 p-3 text-xs text-teal-900">
            <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
            <div>
              <p className="font-semibold">HttpOnly Cookie &amp; Session Security</p>
              <p className="mt-0.5 text-teal-800">
                Refresh tokens are stored in HttpOnly cookies with CSRF protection and immediate
                session revocation. Synthetic accounts only.
              </p>
            </div>
          </div>

          {statusMessage && (
            <div
              role="status"
              className="mb-4 flex items-start gap-2.5 rounded-lg border border-teal-200 bg-teal-50 p-3 text-xs text-teal-900"
            >
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
              <span>{statusMessage}</span>
            </div>
          )}

          {errorMessage && (
            <div
              role="alert"
              className="mb-4 flex items-start gap-2.5 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-700" aria-hidden="true" />
              <span>{errorMessage}</span>
            </div>
          )}

          {isRestoringSession ? (
            <div className="flex items-center justify-center gap-2 py-8 text-sm text-slate-600">
              <Loader2 className="h-4 w-4 animate-spin text-blue-600" aria-hidden="true" />
              <span>Checking active session...</span>
            </div>
          ) : session ? (
            <div className="space-y-5">
              <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-4">
                <div className="flex items-start justify-between gap-3">
                  <div className="flex items-center gap-2.5">
                    <UserCheck className="h-5 w-5 text-blue-600" aria-hidden="true" />
                    <div>
                      <p className="text-sm font-semibold text-slate-900">
                        {session.user.full_name}
                      </p>
                      <p className="text-xs text-slate-500">{session.user.email}</p>
                    </div>
                  </div>
                  <Badge variant="info">{ROLE_LABELS[session.user.role]}</Badge>
                </div>

                <dl className="mt-4 space-y-2 border-t border-slate-200/80 pt-3 text-xs">
                  <div className="flex items-center justify-between">
                    <dt className="text-slate-500">Account Status</dt>
                    <dd>
                      <Badge variant={session.user.is_active ? "normal" : "alert"}>
                        {session.user.is_active ? "Active" : "Inactive"}
                      </Badge>
                    </dd>
                  </div>
                  {session.expiresInSeconds !== undefined && (
                    <div className="flex items-center justify-between">
                      <dt className="text-slate-500">Access Token TTL</dt>
                      <dd className="font-mono text-slate-800">{session.expiresInSeconds}s</dd>
                    </div>
                  )}
                  <div className="pt-1">
                    <dt className="mb-1 flex items-center gap-1.5 text-slate-500">
                      <Building2 className="h-3.5 w-3.5 text-teal-700" aria-hidden="true" />
                      Active Organization Context
                    </dt>
                    <dd>
                      {session.organizations.length > 0 ? (
                        <select
                          aria-label="Select organization context"
                          value={activeOrganizationId ?? session.organizations[0]?.id ?? ""}
                          onChange={(e) => setActiveOrganizationId(e.target.value || null)}
                          className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-800 focus:border-blue-500 focus:outline-none"
                        >
                          {session.organizations.map((org) => (
                            <option key={org.id} value={org.id}>
                              {org.name} · {ORG_ROLE_LABELS[org.membership_role]}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <span className="text-slate-500">
                          No active organization memberships assigned
                        </span>
                      )}
                    </dd>
                  </div>
                </dl>
              </div>

              <div className="space-y-2.5">
                <Link
                  href="/"
                  className="flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-medium text-white transition-colors hover:bg-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:ring-offset-2"
                >
                  Continue to Workspace
                  <ArrowRight className="h-4 w-4" aria-hidden="true" />
                </Link>

                <div className="grid grid-cols-2 gap-2.5">
                  <button
                    type="button"
                    onClick={handleRefreshToken}
                    disabled={isRefreshing || isSubmitting}
                    className="flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 transition-colors hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    <RefreshCw
                      className={`h-3.5 w-3.5 ${isRefreshing ? "animate-spin" : ""}`}
                      aria-hidden="true"
                    />
                    {isRefreshing ? "Refreshing..." : "Refresh Session"}
                  </button>

                  <button
                    type="button"
                    onClick={handleSignOut}
                    disabled={isSubmitting || isRefreshing}
                    className="flex items-center justify-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50/60 px-3 py-2 text-xs font-medium text-rose-700 transition-colors hover:bg-rose-100/70 disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    <LogOut className="h-3.5 w-3.5" aria-hidden="true" />
                    Sign Out
                  </button>
                </div>
              </div>
            </div>
          ) : (
            <>
              <div
                className="mb-5 grid grid-cols-2 rounded-lg border border-slate-200 bg-slate-100/80 p-1"
                role="tablist"
                aria-label="Authentication mode"
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={mode === "login"}
                  onClick={() => switchMode("login")}
                  className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                    mode === "login"
                      ? "bg-white text-slate-900 shadow-xs"
                      : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  Sign In
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={mode === "register"}
                  onClick={() => switchMode("register")}
                  className={`rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                    mode === "register"
                      ? "bg-white text-slate-900 shadow-xs"
                      : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  Create Account
                </button>
              </div>

              <form onSubmit={handleSubmit} noValidate className="space-y-4">
                {mode === "register" && (
                  <div>
                    <label
                      htmlFor="full-name"
                      className="block text-xs font-medium text-slate-700"
                    >
                      Full Name
                    </label>
                    <input
                      id="full-name"
                      name="fullName"
                      type="text"
                      autoComplete="name"
                      value={fullName}
                      onChange={(e) => {
                        setFullName(e.target.value);
                        if (fieldErrors.fullName) {
                          setFieldErrors((prev) => ({ ...prev, fullName: "" }));
                        }
                      }}
                      disabled={isSubmitting}
                      placeholder="Synthetic User Name"
                      aria-invalid={Boolean(fieldErrors.fullName)}
                      className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100 disabled:bg-slate-100"
                    />
                    {fieldErrors.fullName && (
                      <p className="mt-1 text-xs text-rose-600">{fieldErrors.fullName}</p>
                    )}
                  </div>
                )}

                <div>
                  <label htmlFor="email" className="block text-xs font-medium text-slate-700">
                    Email Address
                  </label>
                  <input
                    id="email"
                    name="email"
                    type="email"
                    autoComplete="email"
                    value={email}
                    onChange={(e) => {
                      setEmail(e.target.value);
                      if (fieldErrors.email) {
                        setFieldErrors((prev) => ({ ...prev, email: "" }));
                      }
                    }}
                    disabled={isSubmitting}
                    placeholder="name@institution.org"
                    aria-invalid={Boolean(fieldErrors.email)}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100 disabled:bg-slate-100"
                  />
                  {fieldErrors.email && (
                    <p className="mt-1 text-xs text-rose-600">{fieldErrors.email}</p>
                  )}
                </div>

                <div>
                  <div className="flex items-center justify-between">
                    <label htmlFor="password" className="block text-xs font-medium text-slate-700">
                      Password
                    </label>
                    <span className="inline-flex items-center gap-1 text-[11px] text-slate-500">
                      <Lock className="h-3 w-3" aria-hidden="true" />
                      Argon2id Protected
                    </span>
                  </div>
                  <div className="relative mt-1.5">
                    <input
                      id="password"
                      name="password"
                      type={showPassword ? "text" : "password"}
                      autoComplete={mode === "login" ? "current-password" : "new-password"}
                      value={password}
                      onChange={(e) => {
                        setPassword(e.target.value);
                        if (fieldErrors.password) {
                          setFieldErrors((prev) => ({ ...prev, password: "" }));
                        }
                      }}
                      disabled={isSubmitting}
                      placeholder={
                        mode === "login"
                          ? "Enter your account password"
                          : "12+ chars with upper, lower, and digit"
                      }
                      aria-invalid={Boolean(fieldErrors.password)}
                      className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 pr-10 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100 disabled:bg-slate-100"
                    />
                    <button
                      type="button"
                      onClick={() => setShowPassword((prev) => !prev)}
                      aria-label={showPassword ? "Hide password" : "Show password"}
                      className="absolute right-2.5 top-2 rounded p-1 text-slate-400 hover:text-slate-600"
                    >
                      {showPassword ? (
                        <EyeOff className="h-4 w-4" aria-hidden="true" />
                      ) : (
                        <Eye className="h-4 w-4" aria-hidden="true" />
                      )}
                    </button>
                  </div>
                  {fieldErrors.password && (
                    <p className="mt-1 text-xs text-rose-600">{fieldErrors.password}</p>
                  )}
                </div>

                <button
                  type="submit"
                  disabled={isSubmitting}
                  className="flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-medium text-white transition-colors hover:bg-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:ring-offset-2 disabled:cursor-not-allowed disabled:bg-blue-400"
                >
                  {isSubmitting ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                      {mode === "login" ? "Signing in..." : "Creating account..."}
                    </>
                  ) : (
                    <>
                      {mode === "login" ? "Sign In" : "Create Synthetic Account"}
                      <ArrowRight className="h-4 w-4" aria-hidden="true" />
                    </>
                  )}
                </button>
              </form>
              {mfaChallengeToken && (
                <form
                  onSubmit={handleMfaSubmit}
                  className="mt-4 space-y-3 rounded-lg border border-blue-200 bg-blue-50/70 p-4"
                >
                  <label htmlFor="mfa-code" className="block text-xs font-semibold text-blue-900">
                    Two-Factor Verification Code (TOTP or Recovery Code)
                  </label>
                  <input
                    id="mfa-code"
                    name="mfa_code"
                    type="text"
                    autoComplete="one-time-code"
                    value={mfaCode}
                    onChange={(e) => setMfaCode(e.target.value)}
                    disabled={isSubmitting}
                    placeholder="123456 or ABCD-EFGH"
                    className="w-full rounded-lg border border-blue-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
                  />
                  <div className="flex gap-2">
                    <button
                      type="submit"
                      disabled={isSubmitting || !mfaCode.trim()}
                      className="flex-1 rounded-lg bg-blue-600 px-3 py-2 text-xs font-medium text-white hover:bg-blue-700 disabled:bg-blue-400"
                    >
                      Verify Second Factor
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setMfaChallengeToken(null);
                        setMfaCode("");
                      }}
                      className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                    >
                      Cancel
                    </button>
                  </div>
                </form>
              )}
              <div className="mt-4 flex items-center justify-between text-xs">
                <button
                  type="button"
                  onClick={() =>
                    setRecoveryPanel((prev) => (prev === "reset" ? "none" : "reset"))
                  }
                  className="font-medium text-blue-600 hover:underline"
                >
                  {recoveryPanel === "reset" ? "Hide Password Recovery" : "Forgot password?"}
                </button>
                <button
                  type="button"
                  onClick={() =>
                    setRecoveryPanel((prev) => (prev === "verify" ? "none" : "verify"))
                  }
                  className="font-medium text-teal-700 hover:underline"
                >
                  {recoveryPanel === "verify" ? "Hide Verification" : "Verify account email"}
                </button>
              </div>
              {recoveryPanel !== "none" && (
                <div className="mt-4 space-y-3 rounded-lg border border-slate-200 bg-slate-50 p-4 text-xs">
                  <p className="font-semibold text-slate-900">
                    {recoveryPanel === "reset"
                      ? "Password Recovery"
                      : "Email Address Verification"}
                  </p>
                  <form onSubmit={handleRequestRecoveryOrVerify} className="flex gap-2">
                    <input
                      type="email"
                      value={recoveryEmail}
                      onChange={(e) => setRecoveryEmail(e.target.value)}
                      placeholder="Account email address"
                      className="flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-slate-900"
                    />
                    <button
                      type="submit"
                      disabled={isSubmitting || !recoveryEmail.trim()}
                      className="rounded-lg bg-slate-800 px-3 py-1.5 font-medium text-white hover:bg-slate-900 disabled:opacity-60"
                    >
                      Send Token
                    </button>
                  </form>
                  <form onSubmit={handleConfirmRecoveryOrVerify} className="space-y-2 border-t border-slate-200 pt-2.5">
                    <input
                      type="text"
                      value={recoveryToken}
                      onChange={(e) => setRecoveryToken(e.target.value)}
                      placeholder={
                        recoveryPanel === "reset"
                          ? "Paste single-use password reset token"
                          : "Paste single-use email verification token"
                      }
                      className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-slate-900"
                    />
                    {recoveryPanel === "reset" && (
                      <input
                        type="password"
                        value={recoveryNewPassword}
                        onChange={(e) => setRecoveryNewPassword(e.target.value)}
                        placeholder="New password (12+ chars, upper/lower/digit)"
                        className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-slate-900"
                      />
                    )}
                    <button
                      type="submit"
                      disabled={
                        isSubmitting ||
                        !recoveryToken.trim() ||
                        (recoveryPanel === "reset" && !recoveryNewPassword)
                      }
                      className="w-full rounded-lg bg-blue-600 px-3 py-1.5 font-medium text-white hover:bg-blue-700 disabled:opacity-60"
                    >
                      {recoveryPanel === "reset"
                        ? "Confirm Password Reset"
                        : "Confirm Email Verification"}
                    </button>
                  </form>
                </div>
              )}
            </>
          )}

          <div className="mt-5 border-t border-slate-100 pt-4 text-center text-xs text-slate-500">
            <p>
              Non-diagnostic information platform ·{" "}
              <Link href="/" className="font-medium text-blue-600 hover:underline">
                Return to Overview
              </Link>
            </p>
          </div>
        </Card>
      </div>
    </div>
  );
}
