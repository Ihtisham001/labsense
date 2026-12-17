"use client";

import Link from "next/link";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  AlertCircle,
  Building2,
  CheckCircle2,
  Clock,
  Loader2,
  MailPlus,
  Send,
  TicketCheck,
  XCircle,
} from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import {
  ApiRequestError,
  createOrganizationInvitation,
  fetchDevInvitationMailbox,
  fetchOrganizationInvitations,
  revokeOrganizationInvitation,
} from "@/lib/api";
import type {
  DevMailboxMessage,
  InvitationChannel,
  InvitationStatus,
  PatientInvitation,
} from "@/types/labsense";

const EMAIL_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const PHONE_REGEX = /^\+?[1-9]\d{6,14}$/;

function statusBadgeVariant(status: InvitationStatus) {
  switch (status) {
    case "accepted":
      return "normal" as const;
    case "pending":
      return "info" as const;
    case "expired":
      return "warning" as const;
    case "revoked":
      return "alert" as const;
  }
}

export default function InvitationsPage() {
  const { user, activeOrganization, isLoading: authLoading } = useTenantContext();
  const [invitations, setInvitations] = useState<PatientInvitation[]>([]);
  const [devMailbox, setDevMailbox] = useState<DevMailboxMessage[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [isCreating, setIsCreating] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const [channel, setChannel] = useState<InvitationChannel>("email");
  const [invitedEmail, setInvitedEmail] = useState("");
  const [invitedPhone, setInvitedPhone] = useState("");
  const [externalRef, setExternalRef] = useState("");
  const [expiresInHours, setExpiresInHours] = useState("72");
  const [fieldError, setFieldError] = useState<string | null>(null);

  const canManageInvitations =
    Boolean(activeOrganization) && activeOrganization?.membership_role !== "viewer";

  const loadInvitations = useCallback(async () => {
    if (!activeOrganization || !canManageInvitations) {
      setInvitations([]);
      return;
    }
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const [rows, mailbox] = await Promise.all([
        fetchOrganizationInvitations(activeOrganization.id),
        fetchDevInvitationMailbox().catch(() => []),
      ]);
      setInvitations(rows);
      setDevMailbox(mailbox);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to load organization invitations.",
      );
    } finally {
      setIsLoading(false);
    }
  }, [activeOrganization, canManageInvitations]);

  useEffect(() => {
    if (authLoading) {
      return;
    }
    if (!user || !activeOrganization || !canManageInvitations) {
      let active = true;
      Promise.resolve().then(() => {
        if (!active) return;
        setInvitations([]);
        setDevMailbox([]);
      });
      return () => {
        active = false;
      };
    }

    const orgId = activeOrganization.id;
    const controller = new AbortController();

    async function fetchInitial() {
      setIsLoading(true);
      setErrorMessage(null);
      try {
        const [rows, mailbox] = await Promise.all([
          fetchOrganizationInvitations(orgId, controller.signal),
          fetchDevInvitationMailbox(controller.signal).catch(() => []),
        ]);
        setInvitations(rows);
        setDevMailbox(mailbox);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load organization invitations.",
        );
      } finally {
        setIsLoading(false);
      }
    }

    void fetchInitial();
    return () => controller.abort();
  }, [authLoading, user, activeOrganization, canManageInvitations]);

  const handleCreate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!activeOrganization) return;

    setFieldError(null);
    setErrorMessage(null);
    setStatusMessage(null);

    if (channel === "email" && !EMAIL_REGEX.test(invitedEmail.trim())) {
      setFieldError("Enter a valid patient email address.");
      return;
    }
    if (channel === "sms") {
      const cleaned = invitedPhone.trim().replace(/[\s\-().]+/g, "");
      if (!PHONE_REGEX.test(cleaned)) {
        setFieldError("Enter a valid phone number (7–15 digits, optional '+' prefix).");
        return;
      }
    }

    const hours = Number.parseInt(expiresInHours, 10);
    if (Number.isNaN(hours) || hours < 1 || hours > 720) {
      setFieldError("Expiration window must be between 1 and 720 hours.");
      return;
    }

    setIsCreating(true);
    try {
      await createOrganizationInvitation(activeOrganization.id, {
        delivery_channel: channel,
        invited_email: channel === "email" ? invitedEmail.trim().toLowerCase() : null,
        invited_phone:
          channel === "sms" ? invitedPhone.trim().replace(/[\s\-().]+/g, "") : null,
        external_patient_reference: externalRef.trim() || null,
        expires_in_hours: hours,
      });
      setInvitedEmail("");
      setInvitedPhone("");
      setExternalRef("");
      setStatusMessage("Patient invitation created and queued via delivery provider.");
      await loadInvitations();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to create patient invitation.",
      );
    } finally {
      setIsCreating(false);
    }
  };

  const handleRevoke = async (invitationId: string) => {
    if (!activeOrganization) return;
    setRevokingId(invitationId);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await revokeOrganizationInvitation(
        activeOrganization.id,
        invitationId,
        "Revoked by organization staff",
      );
      setStatusMessage("Invitation revoked.");
      await loadInvitations();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to revoke invitation.",
      );
    } finally {
      setRevokingId(null);
    }
  };

  if (authLoading) {
    return (
      <Card className="flex items-center justify-center gap-2 p-8 text-sm text-slate-600">
        <Loader2 className="h-4 w-4 animate-spin text-blue-600" aria-hidden="true" />
        <span>Loading organization context...</span>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs text-slate-600">
        <div className="flex items-center gap-2">
          <Building2 className="h-4 w-4 text-teal-700" aria-hidden="true" />
          {activeOrganization ? (
            <span>
              Active Organization:{" "}
              <strong className="font-semibold text-slate-900">
                {activeOrganization.name}
              </strong>{" "}
              ({activeOrganization.membership_role})
            </span>
          ) : (
            <span>No active organization membership selected.</span>
          )}
        </div>
        <Link
          href="/invitations/accept"
          className="inline-flex items-center gap-1.5 font-medium text-blue-600 hover:underline"
        >
          <TicketCheck className="h-4 w-4" aria-hidden="true" />
          Patient? Accept an Invitation
        </Link>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="flex items-start gap-2.5 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-700" aria-hidden="true" />
          <span>{errorMessage}</span>
        </div>
      )}

      {statusMessage && (
        <div
          role="status"
          className="flex items-start gap-2.5 rounded-lg border border-teal-200 bg-teal-50 p-3 text-xs text-teal-900"
        >
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
          <span>{statusMessage}</span>
        </div>
      )}

      {!user || !canManageInvitations ? (
        <Card className="p-6 text-center">
          <MailPlus className="mx-auto h-10 w-10 text-slate-400" aria-hidden="true" />
          <h2 className="mt-3 text-base font-semibold text-slate-900">
            {!user
              ? "Sign in to manage organization invitations"
              : "Organization clinical or admin role required"}
          </h2>
          <p className="mt-1 text-sm text-slate-500">
            {!user
              ? "Authenticated organization staff can invite patients, or patients can accept an invitation directly."
              : "Only organization administrators, doctors, or laboratory staff can send and review invitations."}
          </p>
          <div className="mt-4 flex justify-center gap-3">
            {!user && (
              <Link
                href="/login"
                className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-medium text-white hover:bg-blue-700"
              >
                Sign In
              </Link>
            )}
            <Link
              href="/invitations/accept"
              className="rounded-lg border border-slate-200 bg-white px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              Accept Invitation as Patient
            </Link>
          </div>
        </Card>
      ) : (
        <>
          <div className="grid gap-6 lg:grid-cols-3">
            <Card className="p-5 lg:col-span-1">
              <div className="flex items-center gap-2 border-b border-slate-100 pb-4">
                <MailPlus className="h-5 w-5 text-blue-600" aria-hidden="true" />
                <div>
                  <h2 className="text-base font-semibold text-slate-900">Invite Patient</h2>
                  <p className="text-xs text-slate-500">
                    Single-use hashed token + channel code
                  </p>
                </div>
              </div>

              <form onSubmit={handleCreate} noValidate className="mt-4 space-y-4">
                <div>
                  <label htmlFor="invite-channel" className="block text-xs font-medium text-slate-700">
                    Delivery Channel
                  </label>
                  <select
                    id="invite-channel"
                    value={channel}
                    onChange={(e) => {
                      setChannel(e.target.value as InvitationChannel);
                      setFieldError(null);
                    }}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                  >
                    <option value="email">Email Verification</option>
                    <option value="sms">SMS Verification</option>
                  </select>
                </div>

                {channel === "email" ? (
                  <div>
                    <label htmlFor="invite-email" className="block text-xs font-medium text-slate-700">
                      Patient Email
                    </label>
                    <input
                      id="invite-email"
                      type="email"
                      value={invitedEmail}
                      onChange={(e) => setInvitedEmail(e.target.value)}
                      placeholder="patient@example.org"
                      className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                    />
                  </div>
                ) : (
                  <div>
                    <label htmlFor="invite-phone" className="block text-xs font-medium text-slate-700">
                      Patient Phone
                    </label>
                    <input
                      id="invite-phone"
                      type="tel"
                      value={invitedPhone}
                      onChange={(e) => setInvitedPhone(e.target.value)}
                      placeholder="+919800000001"
                      className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                    />
                  </div>
                )}

                <div>
                  <label htmlFor="invite-ext-ref" className="block text-xs font-medium text-slate-700">
                    Organization Patient Ref (Optional)
                  </label>
                  <input
                    id="invite-ext-ref"
                    type="text"
                    value={externalRef}
                    onChange={(e) => setExternalRef(e.target.value)}
                    placeholder="e.g., LAB-EXT-1042"
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                  />
                </div>

                <div>
                  <label htmlFor="invite-expiry" className="block text-xs font-medium text-slate-700">
                    Expires In (Hours)
                  </label>
                  <input
                    id="invite-expiry"
                    type="number"
                    min={1}
                    max={720}
                    value={expiresInHours}
                    onChange={(e) => setExpiresInHours(e.target.value)}
                    className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                  />
                </div>

                {fieldError && <p className="text-xs text-rose-600">{fieldError}</p>}

                <button
                  type="submit"
                  disabled={isCreating}
                  className="flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-blue-700 disabled:bg-blue-400"
                >
                  {isCreating ? (
                    <>
                      <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                      Sending...
                    </>
                  ) : (
                    <>
                      <Send className="h-4 w-4" aria-hidden="true" />
                      Send Invitation
                    </>
                  )}
                </button>
              </form>
            </Card>

            <Card className="p-5 lg:col-span-2">
              <div className="flex items-center justify-between border-b border-slate-100 pb-4">
                <div>
                  <h2 className="text-base font-semibold text-slate-900">
                    Organization Invitations
                  </h2>
                  <p className="text-xs text-slate-500">
                    Invitations establish organization links only; patient consent remains separate.
                  </p>
                </div>
                <Badge variant="neutral">{invitations.length} total</Badge>
              </div>

              {isLoading ? (
                <div className="flex items-center justify-center gap-2 py-10 text-sm text-slate-500">
                  <Loader2 className="h-4 w-4 animate-spin text-blue-600" aria-hidden="true" />
                  <span>Loading invitations...</span>
                </div>
              ) : invitations.length === 0 ? (
                <div className="py-10 text-center text-sm text-slate-500">
                  No patient invitations have been created for this organization yet.
                </div>
              ) : (
                <div className="mt-4 overflow-x-auto">
                  <table className="w-full min-w-[600px] text-left text-xs">
                    <thead>
                      <tr className="border-b border-slate-200 font-semibold uppercase tracking-wide text-slate-500">
                        <th className="py-2.5 pr-3">Recipient</th>
                        <th className="py-2.5 pr-3">Org Ref</th>
                        <th className="py-2.5 pr-3">Status</th>
                        <th className="py-2.5 pr-3">Expiry</th>
                        <th className="py-2.5 text-right">Action</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {invitations.map((inv) => (
                        <tr key={inv.id}>
                          <td className="py-3 pr-3 font-medium text-slate-900">
                            <div>{inv.invited_email || inv.invited_phone}</div>
                            <div className="text-[11px] uppercase text-slate-400">
                              {inv.delivery_channel}
                            </div>
                          </td>
                          <td className="py-3 pr-3 font-mono text-slate-600">
                            {inv.external_patient_reference ?? "—"}
                          </td>
                          <td className="py-3 pr-3">
                            <Badge variant={statusBadgeVariant(inv.status)}>{inv.status}</Badge>
                          </td>
                          <td className="py-3 pr-3 text-slate-600">
                            <span className="inline-flex items-center gap-1">
                              <Clock className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
                              {inv.expires_at.slice(0, 16).replace("T", " ")} UTC
                            </span>
                          </td>
                          <td className="py-3 text-right">
                            {inv.status === "pending" ? (
                              <button
                                type="button"
                                disabled={revokingId === inv.id}
                                onClick={() => void handleRevoke(inv.id)}
                                className="inline-flex items-center gap-1 rounded-md border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                              >
                                <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
                                {revokingId === inv.id ? "Revoking..." : "Revoke"}
                              </button>
                            ) : (
                              <span className="text-slate-400">—</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          </div>

          {devMailbox.length > 0 && (
            <Card className="border-amber-200 bg-amber-50/50 p-5">
              <div className="flex items-center justify-between border-b border-amber-200/70 pb-3">
                <div>
                  <h3 className="text-sm font-semibold text-amber-950">
                    Local Development Mailbox (Disabled in Production)
                  </h3>
                  <p className="text-xs text-amber-800">
                    Simulated outbound email/SMS dispatches for local development testing only.
                  </p>
                </div>
                <Badge variant="warning">Dev Only</Badge>
              </div>
              <div className="mt-3 space-y-2">
                {devMailbox.map((msg) => (
                  <div
                    key={msg.invitation_id}
                    className="rounded-lg border border-amber-200 bg-white p-3 text-xs"
                  >
                    <p className="font-medium text-slate-900">
                      To: {msg.recipient} ({msg.channel.toUpperCase()}) · {msg.organization_name}
                    </p>
                    <p className="mt-1 font-mono text-[11px] text-slate-700">
                      Token: {msg.invitation_token} · Verification Code: {msg.verification_code}
                    </p>
                  </div>
                ))}
              </div>
            </Card>
          )}
        </>
      )}
    </div>
  );
}
