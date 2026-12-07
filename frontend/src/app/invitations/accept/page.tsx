"use client";

import Link from "next/link";
import { Suspense, useState, type FormEvent } from "react";
import { useSearchParams } from "next/navigation";
import {
  AlertCircle,
  CheckCircle2,
  Loader2,
  ShieldCheck,
  TicketCheck,
} from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Card } from "@/components/ui/Card";
import { acceptPatientInvitation, ApiRequestError } from "@/lib/api";
import type { AcceptInvitationResponse } from "@/types/labsense";

function AcceptInvitationForm() {
  const searchParams = useSearchParams();
  const { user, isLoading: authLoading, refreshOrganizations } = useTenantContext();

  const [token, setToken] = useState(searchParams.get("token") ?? "");
  const [verificationCode, setVerificationCode] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [accepted, setAccepted] = useState<AcceptInvitationResponse | null>(null);

  const handleAccept = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setErrorMessage(null);
    setAccepted(null);

    if (token.trim().length < 20) {
      setErrorMessage("Enter a valid invitation token.");
      return;
    }
    if (verificationCode.trim().length < 6) {
      setErrorMessage("Enter the verification code sent to your email or phone.");
      return;
    }

    setIsSubmitting(true);
    try {
      const result = await acceptPatientInvitation({
        invitation_token: token.trim(),
        verification_code: verificationCode.trim().toUpperCase(),
      });
      setAccepted(result);
      await refreshOrganizations();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to accept invitation.",
      );
    } finally {
      setIsSubmitting(false);
    }
  };

  if (authLoading) {
    return (
      <Card className="flex items-center justify-center gap-2 p-8 text-sm text-slate-600">
        <Loader2 className="h-4 w-4 animate-spin text-blue-600" aria-hidden="true" />
        <span>Verifying account session...</span>
      </Card>
    );
  }

  if (!user) {
    return (
      <Card className="mx-auto max-w-lg p-6 text-center sm:p-8">
        <TicketCheck className="mx-auto h-10 w-10 text-blue-600" aria-hidden="true" />
        <h2 className="mt-3 text-lg font-semibold text-slate-900">
          Sign in as a Patient to Accept Invitation
        </h2>
        <p className="mt-1 text-sm text-slate-600">
          Invitation acceptance requires an authenticated patient account matching the invited
          email or phone channel.
        </p>
        <Link
          href="/login"
          className="mt-4 inline-flex items-center justify-center rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
        >
          Sign In or Register
        </Link>
      </Card>
    );
  }

  return (
    <Card className="mx-auto max-w-lg p-6 sm:p-8">
      <div className="mb-5 flex items-start gap-2.5 rounded-lg border border-teal-200 bg-teal-50/80 p-3 text-xs text-teal-900">
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
        <div>
          <p className="font-semibold">Channel-Verified Onboarding Only</p>
          <p className="mt-0.5 text-teal-800">
            Accepting an invitation connects your profile to the organization. It does not grant
            consent to access your clinical records.
          </p>
        </div>
      </div>

      {errorMessage && (
        <div
          role="alert"
          className="mb-4 flex items-start gap-2.5 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-900"
        >
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-700" aria-hidden="true" />
          <span>{errorMessage}</span>
        </div>
      )}

      {accepted ? (
        <div className="space-y-4 rounded-lg border border-teal-200 bg-teal-50/50 p-4 text-sm">
          <div className="flex items-start gap-2.5 text-teal-900">
            <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-teal-700" aria-hidden="true" />
            <div>
              <p className="font-semibold">Joined {accepted.organization_name}</p>
              <p className="mt-1 text-xs text-teal-800">{accepted.message}</p>
              {accepted.external_patient_reference && (
                <p className="mt-2 font-mono text-xs text-slate-700">
                  Organization Reference: {accepted.external_patient_reference}
                </p>
              )}
            </div>
          </div>
          <div className="flex gap-3">
            <Link
              href="/patients/profile"
              className="rounded-lg bg-blue-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-blue-700"
            >
              View My Profile
            </Link>
            <Link
              href="/"
              className="rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              Return to Overview
            </Link>
          </div>
        </div>
      ) : (
        <form onSubmit={handleAccept} noValidate className="space-y-4">
          <div>
            <label htmlFor="invitation-token" className="block text-xs font-medium text-slate-700">
              Invitation Token
            </label>
            <input
              id="invitation-token"
              type="text"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Paste single-use invitation token"
              className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-xs text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
            />
          </div>

          <div>
            <label htmlFor="verification-code" className="block text-xs font-medium text-slate-700">
              Channel Verification Code
            </label>
            <input
              id="verification-code"
              type="text"
              value={verificationCode}
              onChange={(e) => setVerificationCode(e.target.value)}
              placeholder="8-character code from email or SMS"
              className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-sm uppercase text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
            />
          </div>

          <button
            type="submit"
            disabled={isSubmitting}
            className="flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-blue-700 disabled:bg-blue-400"
          >
            {isSubmitting ? (
              <>
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                Verifying...
              </>
            ) : (
              <>
                <TicketCheck className="h-4 w-4" aria-hidden="true" />
                Verify &amp; Accept Invitation
              </>
            )}
          </button>
        </form>
      )}
    </Card>
  );
}

export default function AcceptInvitationPage() {
  return (
    <Suspense
      fallback={
        <Card className="flex items-center justify-center gap-2 p-8 text-sm text-slate-600">
          <Loader2 className="h-4 w-4 animate-spin text-blue-600" aria-hidden="true" />
          <span>Loading invitation acceptance form...</span>
        </Card>
      }
    >
      <AcceptInvitationForm />
    </Suspense>
  );
}
