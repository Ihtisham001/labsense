"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Database,
  KeyRound,
  Loader2,
  MailCheck,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import { useBackendHealth } from "@/hooks/useBackendHealth";
import {
  ApiRequestError,
  confirmEmailVerification,
  confirmMfaEnrollment,
  disableMfaAccount,
  fetchActiveSessions,
  fetchCurrentUser,
  fetchMfaStatus,
  fetchSystemInfo,
  getApiBaseUrl,
  regenerateMfaRecoveryCodes,
  requestEmailVerification,
  revokeOtherSessions,
  revokeSessionById,
  startMfaEnrollment,
} from "@/lib/api";
import type {
  ActiveSessionItem,
  MfaEnrollStartResponse,
  MfaStatusResponse,
  SystemInfoStatus,
} from "@/types/labsense";

export default function SettingsPage() {
  const health = useBackendHealth();
  const { user: currentUser, setAuthenticatedContext, organizations } = useTenantContext();
  const isAuthenticated = currentUser !== null;

  const [systemInfo, setSystemInfo] = useState<SystemInfoStatus | null>(null);
  const [mfaStatus, setMfaStatus] = useState<MfaStatusResponse | null>(null);
  const [sessions, setSessions] = useState<ActiveSessionItem[]>([]);

  const [pendingEnrollment, setPendingEnrollment] = useState<MfaEnrollStartResponse | null>(null);
  const [enrollPassword, setEnrollPassword] = useState("");
  const [enrollConfirmCode, setEnrollConfirmCode] = useState("");
  const [issuedRecoveryCodes, setIssuedRecoveryCodes] = useState<string[] | null>(null);

  const [reauthPassword, setReauthPassword] = useState("");
  const [reauthCode, setReauthCode] = useState("");
  const [verificationToken, setVerificationToken] = useState("");

  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const loadSecurityState = useCallback(
    async (signal?: AbortSignal) => {
      const info = await fetchSystemInfo(signal);
      if (info) {
        setSystemInfo(info);
      }
      if (!isAuthenticated) {
        setMfaStatus(null);
        setSessions([]);
        return;
      }
      const [statusResp, sessResp] = await Promise.all([
        fetchMfaStatus(signal).catch(() => null),
        fetchActiveSessions(signal).catch(() => null),
      ]);
      if (statusResp) setMfaStatus(statusResp);
      if (sessResp) setSessions(sessResp.items);
    },
    [isAuthenticated],
  );

  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;
    async function refreshOnMount() {
      const info = await fetchSystemInfo(controller.signal);
      if (!cancelled && info) {
        setSystemInfo(info);
      }
      if (!isAuthenticated) {
        if (!cancelled) {
          setMfaStatus(null);
          setSessions([]);
        }
        return;
      }
      const [statusResp, sessResp] = await Promise.all([
        fetchMfaStatus(controller.signal).catch(() => null),
        fetchActiveSessions(controller.signal).catch(() => null),
      ]);
      if (!cancelled) {
        if (statusResp) setMfaStatus(statusResp);
        if (sessResp) setSessions(sessResp.items);
      }
    }
    void refreshOnMount();
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [isAuthenticated]);

  const handleStartMfaEnroll = async () => {
    setErrorMessage(null);
    setFeedback(null);
    setIssuedRecoveryCodes(null);
    setBusyAction("mfa_start");
    try {
      const started = await startMfaEnrollment(enrollPassword || undefined);
      setPendingEnrollment(started);
      setFeedback(
        "Secret generated. Add it to your authenticator app and enter the 6-digit code to activate MFA.",
      );
    } catch (err) {
      setErrorMessage(err instanceof ApiRequestError ? err.message : "Failed to start MFA setup.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleConfirmMfaEnroll = async (e: FormEvent) => {
    e.preventDefault();
    if (!enrollConfirmCode.trim()) return;
    setErrorMessage(null);
    setFeedback(null);
    setBusyAction("mfa_confirm");
    try {
      const confirmed = await confirmMfaEnrollment(
        enrollConfirmCode.trim(),
        enrollPassword || undefined,
      );
      setPendingEnrollment(null);
      setEnrollPassword("");
      setEnrollConfirmCode("");
      setIssuedRecoveryCodes(confirmed.recovery_codes);
      setFeedback(confirmed.message);
      await loadSecurityState();
    } catch (err) {
      setErrorMessage(err instanceof ApiRequestError ? err.message : "MFA verification failed.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleRegenerateCodes = async (e: FormEvent) => {
    e.preventDefault();
    if (!reauthPassword || !reauthCode.trim()) return;
    setErrorMessage(null);
    setFeedback(null);
    setBusyAction("mfa_regen");
    try {
      const regen = await regenerateMfaRecoveryCodes(reauthPassword, reauthCode.trim());
      setIssuedRecoveryCodes(regen.recovery_codes);
      setReauthPassword("");
      setReauthCode("");
      setFeedback(regen.message);
      await loadSecurityState();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Could not regenerate recovery codes.",
      );
    } finally {
      setBusyAction(null);
    }
  };

  const handleDisableMfa = async () => {
    if (!reauthPassword || !reauthCode.trim()) {
      setErrorMessage("Enter your current password and a valid TOTP or recovery code to disable MFA.");
      return;
    }
    setErrorMessage(null);
    setFeedback(null);
    setBusyAction("mfa_disable");
    try {
      await disableMfaAccount(reauthPassword, reauthCode.trim());
      setReauthPassword("");
      setReauthCode("");
      setIssuedRecoveryCodes(null);
      setFeedback("Two-factor authentication has been disabled.");
      await loadSecurityState();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "MFA disablement requires valid reauthentication.",
      );
    } finally {
      setBusyAction(null);
    }
  };

  const handleRequestEmailVerification = async () => {
    setErrorMessage(null);
    setFeedback(null);
    setBusyAction("email_req");
    try {
      const res = await requestEmailVerification(currentUser?.email);
      setFeedback(res.message);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Could not dispatch verification email.",
      );
    } finally {
      setBusyAction(null);
    }
  };

  const handleConfirmEmailVerification = async (e: FormEvent) => {
    e.preventDefault();
    if (!verificationToken.trim()) return;
    setErrorMessage(null);
    setFeedback(null);
    setBusyAction("email_confirm");
    try {
      const res = await confirmEmailVerification(verificationToken.trim());
      setVerificationToken("");
      const updatedUser = await fetchCurrentUser();
      setAuthenticatedContext(updatedUser, organizations);
      setFeedback(res.message);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Verification token is invalid or expired.",
      );
    } finally {
      setBusyAction(null);
    }
  };

  const handleRevokeSession = async (sessionId: string) => {
    setErrorMessage(null);
    setFeedback(null);
    setBusyAction(`revoke_${sessionId}`);
    try {
      const res = await revokeSessionById(sessionId);
      setFeedback(res.message);
      await loadSecurityState();
    } catch (err) {
      setErrorMessage(err instanceof ApiRequestError ? err.message : "Failed to revoke session.");
    } finally {
      setBusyAction(null);
    }
  };

  const handleRevokeOtherSessions = async () => {
    setErrorMessage(null);
    setFeedback(null);
    setBusyAction("revoke_others");
    try {
      const res = await revokeOtherSessions();
      setFeedback(res.message);
      await loadSecurityState();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to revoke other sessions.",
      );
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <div className="space-y-6">
      <SyntheticNotice compact />

      {errorMessage && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{errorMessage}</span>
        </div>
      )}

      {feedback && (
        <div
          role="status"
          className="flex items-start gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800"
        >
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{feedback}</span>
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        <Card className="p-5">
          <div className="flex items-center gap-2.5 border-b border-slate-100 pb-4">
            <Database className="h-5 w-5 text-blue-600" aria-hidden="true" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">
                Backend, Storage &amp; Scanner Readiness
              </h2>
              <p className="text-xs text-slate-500">
                Live runtime probe reporting true infrastructure status
              </p>
            </div>
          </div>

          <dl className="mt-4 space-y-3 text-sm">
            <div className="flex items-center justify-between">
              <dt className="text-slate-600">Configured API Base URL</dt>
              <dd className="font-mono text-xs text-slate-900">{getApiBaseUrl()}</dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-slate-600">API Health Status</dt>
              <dd>
                <Badge
                  variant={
                    health.status === "ok"
                      ? "normal"
                      : health.status === "degraded"
                        ? "warning"
                        : "neutral"
                  }
                >
                  {health.status}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-slate-600">PostgreSQL Status</dt>
              <dd>
                <Badge variant={health.database === "connected" ? "normal" : "neutral"}>
                  {health.database}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-slate-600">Upload Malware Scanner</dt>
              <dd>
                <Badge variant={systemInfo?.malware_scanner_active ? "normal" : "warning"}>
                  {systemInfo?.malware_scanner_active
                    ? `Active (${systemInfo.malware_scanner_status})`
                    : `Inactive (${systemInfo?.malware_scanner_status ?? "unknown"})`}
                </Badge>
              </dd>
            </div>
          </dl>
        </Card>

        <Card className="p-5">
          <div className="flex items-center gap-2.5 border-b border-slate-100 pb-4">
            <MailCheck className="h-5 w-5 text-teal-600" aria-hidden="true" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">
                Account Verification &amp; Recovery
              </h2>
              <p className="text-xs text-slate-500">
                Single-use SHA-256 hashed verification and password-reset tokens
              </p>
            </div>
          </div>

          {!isAuthenticated || !currentUser ? (
            <div className="mt-4 space-y-3 text-sm text-slate-600">
              <p>Sign in to manage MFA, email verification, and active sessions.</p>
              <Link
                href="/login"
                className="inline-flex items-center rounded-lg bg-blue-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-blue-700"
              >
                Open Authentication &amp; Recovery
              </Link>
            </div>
          ) : (
            <div className="mt-4 space-y-4 text-sm">
              <div className="flex items-center justify-between">
                <span className="text-slate-600">Account Email ({currentUser.email})</span>
                <Badge variant={currentUser.email_verified ? "normal" : "warning"}>
                  {currentUser.email_verified ? "Verified" : "Unverified"}
                </Badge>
              </div>
              {!currentUser.email_verified && (
                <>
                  <button
                    type="button"
                    disabled={busyAction !== null}
                    onClick={handleRequestEmailVerification}
                    className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-60"
                  >
                    {busyAction === "email_req" ? "Sending..." : "Request Verification Email"}
                  </button>
                  <form onSubmit={handleConfirmEmailVerification} className="flex gap-2">
                    <input
                      type="text"
                      value={verificationToken}
                      onChange={(e) => setVerificationToken(e.target.value)}
                      placeholder="Paste single-use verification token"
                      className="flex-1 rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-900"
                    />
                    <button
                      type="submit"
                      disabled={busyAction !== null || !verificationToken.trim()}
                      className="rounded-lg bg-teal-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-700 disabled:opacity-60"
                    >
                      Verify
                    </button>
                  </form>
                </>
              )}
              <div className="border-t border-slate-100 pt-3 text-xs text-slate-500">
                Need to rotate a forgotten password?{" "}
                <Link href="/login" className="font-medium text-blue-600 hover:underline">
                  Use Password Recovery on /login
                </Link>
              </div>
            </div>
          )}
        </Card>
      </div>

      {isAuthenticated && currentUser && (
        <div className="grid gap-6 lg:grid-cols-2">
          <Card className="p-5">
            <div className="flex items-center justify-between border-b border-slate-100 pb-4">
              <div className="flex items-center gap-2.5">
                <KeyRound className="h-5 w-5 text-blue-600" aria-hidden="true" />
                <div>
                  <h2 className="text-base font-semibold text-slate-900">
                    Two-Factor Authentication (TOTP MFA)
                  </h2>
                  <p className="text-xs text-slate-500">
                    AES-256-GCM protected TOTP secret and single-use recovery codes
                  </p>
                </div>
              </div>
              <Badge variant={mfaStatus?.mfa_enabled ? "normal" : "warning"}>
                {mfaStatus?.mfa_enabled ? "Enabled" : "Disabled"}
              </Badge>
            </div>

            <div className="mt-4 space-y-4 text-sm">
              {issuedRecoveryCodes && (
                <div className="rounded-lg border border-amber-300 bg-amber-50 p-3.5 text-xs text-amber-950">
                  <p className="font-semibold">
                    Save your single-use recovery codes now — they will not be displayed again:
                  </p>
                  <div className="mt-2 grid grid-cols-2 gap-1.5 font-mono">
                    {issuedRecoveryCodes.map((code) => (
                      <span
                        key={code}
                        className="rounded bg-white/90 px-2 py-1 text-center text-slate-900"
                      >
                        {code}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {!mfaStatus?.mfa_enabled ? (
                <>
                  {!pendingEnrollment ? (
                    <div className="space-y-2.5">
                      <input
                        type="password"
                        value={enrollPassword}
                        onChange={(e) => setEnrollPassword(e.target.value)}
                        placeholder="Current password (required in staging/prod)"
                        className="w-full rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-900"
                      />
                      <button
                        type="button"
                        disabled={busyAction !== null}
                        onClick={handleStartMfaEnroll}
                        className="rounded-lg bg-blue-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-60"
                      >
                        {busyAction === "mfa_start" ? "Starting..." : "Enroll Authenticator App"}
                      </button>
                    </div>
                  ) : (
                    <form onSubmit={handleConfirmMfaEnroll} className="space-y-3">
                      <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                        <p className="font-medium text-slate-700">Manual Base32 Secret:</p>
                        <p className="mt-1 break-all font-mono text-slate-900">
                          {pendingEnrollment.secret}
                        </p>
                        <p className="mt-2 font-medium text-slate-700">Provisioning URI:</p>
                        <p className="mt-1 break-all font-mono text-[11px] text-slate-600">
                          {pendingEnrollment.otpauth_uri}
                        </p>
                      </div>
                      <div className="flex gap-2">
                        <input
                          type="text"
                          value={enrollConfirmCode}
                          onChange={(e) => setEnrollConfirmCode(e.target.value)}
                          placeholder="Enter 6-digit authenticator code"
                          className="flex-1 rounded-lg border border-slate-200 px-3 py-2 text-xs text-slate-900"
                        />
                        <button
                          type="submit"
                          disabled={busyAction !== null || !enrollConfirmCode.trim()}
                          className="rounded-lg bg-blue-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-60"
                        >
                          {busyAction === "mfa_confirm" ? "Verifying..." : "Confirm MFA"}
                        </button>
                      </div>
                    </form>
                  )}
                </>
              ) : (
                <div className="space-y-4">
                  <p className="text-xs text-slate-600">
                    Unused recovery codes remaining:{" "}
                    <span className="font-semibold text-slate-900">
                      {mfaStatus.unused_recovery_codes_count}
                    </span>
                  </p>
                  <form onSubmit={handleRegenerateCodes} className="space-y-2.5 border-t border-slate-100 pt-3">
                    <p className="text-xs font-semibold text-slate-800">
                      Reauthenticate to Regenerate Codes or Disable MFA
                    </p>
                    <input
                      type="password"
                      value={reauthPassword}
                      onChange={(e) => setReauthPassword(e.target.value)}
                      placeholder="Current account password"
                      className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-900"
                    />
                    <input
                      type="text"
                      value={reauthCode}
                      onChange={(e) => setReauthCode(e.target.value)}
                      placeholder="6-digit TOTP code (or recovery code when disabling)"
                      className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-900"
                    />
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="submit"
                        disabled={busyAction !== null || !reauthPassword || !reauthCode.trim()}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-60"
                      >
                        <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                        Regenerate Recovery Codes
                      </button>
                      <button
                        type="button"
                        disabled={busyAction !== null || !reauthPassword || !reauthCode.trim()}
                        onClick={handleDisableMfa}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-100 disabled:opacity-60"
                      >
                        <ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" />
                        Disable MFA
                      </button>
                    </div>
                  </form>
                </div>
              )}
            </div>
          </Card>

          <Card className="p-5">
            <div className="flex items-center justify-between border-b border-slate-100 pb-4">
              <div className="flex items-center gap-2.5">
                <ShieldCheck className="h-5 w-5 text-teal-600" aria-hidden="true" />
                <div>
                  <h2 className="text-base font-semibold text-slate-900">Active Sessions</h2>
                  <p className="text-xs text-slate-500">
                    Revoking any session immediately invalidates its refresh family and JWT
                  </p>
                </div>
              </div>
              {sessions.length > 1 && (
                <button
                  type="button"
                  disabled={busyAction !== null}
                  onClick={handleRevokeOtherSessions}
                  className="rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-100 disabled:opacity-60"
                >
                  Revoke Others
                </button>
              )}
            </div>

            <div className="mt-4 space-y-2.5 text-xs">
              {sessions.length === 0 ? (
                <p className="text-slate-500">No active sessions found.</p>
              ) : (
                sessions.map((item) => (
                  <div
                    key={item.session_id}
                    className="flex items-center justify-between rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-2.5"
                  >
                    <div>
                      <p className="font-mono text-[11px] text-slate-800">
                        {item.session_id.slice(0, 8)}...{" "}
                        {item.is_current && <Badge variant="normal">Current</Badge>}
                      </p>
                      <p className="mt-0.5 text-[11px] text-slate-500">
                        Expires: {new Date(item.expires_at).toLocaleString()}
                      </p>
                    </div>
                    {!item.is_current && (
                      <button
                        type="button"
                        disabled={busyAction !== null}
                        onClick={() => handleRevokeSession(item.session_id)}
                        className="inline-flex items-center gap-1 rounded border border-rose-200 bg-white px-2 py-1 text-[11px] font-medium text-rose-700 hover:bg-rose-50"
                      >
                        {busyAction === `revoke_${item.session_id}` ? (
                          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                        ) : (
                          <Trash2 className="h-3 w-3" aria-hidden="true" />
                        )}
                        Revoke
                      </button>
                    )}
                  </div>
                ))
              )}
            </div>
          </Card>
        </div>
      )}
    </div>
  );
}
