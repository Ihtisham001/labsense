"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2 } from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Card } from "@/components/ui/Card";
import { ApiRequestError, completeSmartCallback } from "@/lib/api";
import { SMART_PENDING_STORAGE_KEY } from "@/types/labsense";

function SmartCallbackContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { user, activeOrganization, isLoading: isAuthLoading } = useTenantContext();

  // Capture query params synchronously on mount so URL scrubbing does not wipe Next.js searchParams
  // while TenantContext is still hydrating the authenticated user session.
  const [callbackParams] = useState(() => ({
    code: searchParams.get("code")?.trim() ?? "",
    state: searchParams.get("state")?.trim() ?? "",
    oauthError: searchParams.get("error")?.trim() ?? "",
    oauthErrorDesc: searchParams.get("error_description")?.trim() ?? "",
  }));
  const { code, state, oauthError, oauthErrorDesc } = callbackParams;

  const [exchangeOutcome, setExchangeOutcome] = useState<{
    status: "processing" | "success" | "error";
    message: string;
  }>({
    status: "processing",
    message: "Verifying SMART OAuth callback & PKCE state...",
  });

  const pendingLaunch = useMemo(() => {
    let orgId = activeOrganization?.id ?? "";
    let integrationId = "";
    if (typeof window !== "undefined") {
      try {
        const raw = window.sessionStorage.getItem(SMART_PENDING_STORAGE_KEY);
        if (raw) {
          const parsed = JSON.parse(raw) as {
            organizationId?: string;
            integrationId?: string;
          };
          if (parsed.organizationId) {
            orgId = parsed.organizationId;
          }
          if (parsed.integrationId) {
            integrationId = parsed.integrationId;
          }
        }
      } catch {
        // Ignore storage parsing errors
      }
    }
    return { orgId, integrationId };
  }, [activeOrganization]);

  const syncValidationError = useMemo(() => {
    if (isAuthLoading) {
      return null;
    }
    if (!user) {
      return "Please sign in to LabSense before completing the SMART OAuth callback.";
    }
    if (oauthError) {
      return oauthErrorDesc
        ? `SMART authorization server returned error (${oauthError}): ${oauthErrorDesc}`
        : `SMART authorization server returned error: ${oauthError}`;
    }
    if (!code || !state) {
      return "Missing OAuth authorization code or state query parameter.";
    }
    if (!pendingLaunch.orgId || !pendingLaunch.integrationId) {
      return "Missing pending SMART launch context in browser session. Return to /integrations and restart authorization.";
    }
    return null;
  }, [isAuthLoading, user, oauthError, oauthErrorDesc, code, state, pendingLaunch]);

  const hasSubmittedRef = useRef(false);

  useEffect(() => {
    if (typeof window !== "undefined" && window.location.search) {
      // Scrub OAuth authorization code & state from browser URL/history immediately.
      window.history.replaceState(null, "", window.location.pathname);
    }
    if (isAuthLoading || syncValidationError || hasSubmittedRef.current) {
      return;
    }
    hasSubmittedRef.current = true;
    const controller = new AbortController();
    completeSmartCallback(
      pendingLaunch.orgId,
      pendingLaunch.integrationId,
      { code, state },
      controller.signal,
    )
      .then((updated) => {
        setExchangeOutcome({
          status: "success",
          message: `SMART OAuth authorization succeeded for "${updated.name}". Encrypted tokens are stored server-side.`,
        });
        window.setTimeout(() => {
          router.replace("/integrations");
        }, 1200);
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          hasSubmittedRef.current = false;
          return;
        }
        setExchangeOutcome({
          status: "error",
          message:
            err instanceof ApiRequestError
              ? err.message
              : "Failed to verify SMART OAuth authorization code.",
        });
      })
      .finally(() => {
        if (controller.signal.aborted) {
          return;
        }
        try {
          window.sessionStorage.removeItem(SMART_PENDING_STORAGE_KEY);
        } catch {
          // ignore
        }
      });

    return () => controller.abort();
  }, [isAuthLoading, syncValidationError, pendingLaunch, code, state, router]);

  const effectiveStatus = syncValidationError ? "error" : exchangeOutcome.status;
  const effectiveMessage = syncValidationError ?? exchangeOutcome.message;

  return (
    <div className="mx-auto max-w-xl py-10">
      <Card className="p-6">
        <h1 className="mb-3 text-base font-semibold text-slate-900">
          SMART on FHIR OAuth Callback
        </h1>
        <div className="flex items-start gap-3 text-sm">
          {effectiveStatus === "processing" && (
            <Loader2 className="mt-0.5 h-5 w-5 shrink-0 animate-spin text-clinical-600" />
          )}
          {effectiveStatus === "success" && (
            <CheckCircle2 className="mt-0.5 h-5 w-5 shrink-0 text-emerald-600" />
          )}
          {effectiveStatus === "error" && (
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-rose-600" />
          )}
          <div className="space-y-3">
            <p className="text-slate-700">{effectiveMessage}</p>
            <Link
              href="/integrations"
              className="inline-flex items-center rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              Return to Integrations Dashboard
            </Link>
          </div>
        </div>
      </Card>
    </div>
  );
}

export default function SmartCallbackPage() {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-[200px] items-center justify-center text-sm text-slate-600">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          Processing SMART OAuth callback...
        </div>
      }
    >
      <SmartCallbackContent />
    </Suspense>
  );
}
