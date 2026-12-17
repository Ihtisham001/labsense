"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { Suspense, useCallback, useEffect, useState } from "react";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  KeyRound,
  Loader2,
  Network,
  Plus,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import {
  ApiRequestError,
  completeSmartCallback,
  configureInboundIntegration,
  createOrganizationIntegration,
  discoverOrganizationIntegration,
  initiateSmartAuthorize,
  listIntegrationTransfers,
  listOrganizationIntegrations,
  queueOutboundFhirTransfer,
  refreshIntegrationToken,
  revokeIntegrationToken,
} from "@/lib/api";
import {
  SMART_PENDING_STORAGE_KEY,
  type ExternalIntegrationRecord,
  type InboundIntegrationConfigRecord,
  type IntegrationAuthMethod,
  type IntegrationConnectionStatus,
  type IntegrationEnvironmentType,
  type OutboundTransferJobRecord,
} from "@/types/labsense";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function getConnectionBadgeVariant(
  connStatus: IntegrationConnectionStatus,
): "normal" | "warning" | "alert" | "neutral" {
  if (connStatus === "connected") {
    return "normal";
  }
  if (connStatus === "auth_required") {
    return "warning";
  }
  if (connStatus === "error") {
    return "alert";
  }
  return "neutral";
}

function getTransferBadgeVariant(
  transferStatus: OutboundTransferJobRecord["status"],
): "normal" | "warning" | "alert" | "neutral" {
  if (transferStatus === "completed") {
    return "normal";
  }
  if (transferStatus === "queued" || transferStatus === "processing") {
    return "warning";
  }
  if (transferStatus === "failed") {
    return "alert";
  }
  return "neutral";
}

function formatDateTime(value: string | null): string {
  if (!value) {
    return "Never";
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function SectionCard({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle?: string;
  children: ReactNode;
}) {
  return (
    <Card className="p-5">
      <div className="mb-4">
        <h2 className="text-base font-semibold text-slate-900">{title}</h2>
        {subtitle && <p className="mt-0.5 text-xs text-slate-500">{subtitle}</p>}
      </div>
      {children}
    </Card>
  );
}

function IntegrationsDashboardContent() {
  const { user, activeOrganization, isLoading: isAuthLoading } = useTenantContext();
  const activeOrgId = activeOrganization?.id ?? null;

  const [integrations, setIntegrations] = useState<ExternalIntegrationRecord[]>([]);
  const [inboundEnabled, setInboundEnabled] = useState(false);
  const [prodInteropActive, setProdInteropActive] = useState(false);
  const [transfers, setTransfers] = useState<OutboundTransferJobRecord[]>([]);
  const [selectedId, setSelectedId] = useState<string>("");

  const [isLoading, setIsLoading] = useState(false);
  const [isMutating, setIsMutating] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [inboundConfigResult, setInboundConfigResult] =
    useState<InboundIntegrationConfigRecord | null>(null);

  // Registration form state
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [regName, setRegName] = useState("");
  const [regEnvType, setRegEnvType] = useState<IntegrationEnvironmentType>("sandbox");
  const [regIsLocalSandbox, setRegIsLocalSandbox] = useState(true);
  const [regFhirBaseUrl, setRegFhirBaseUrl] = useState("");
  const [regAuthMethod, setRegAuthMethod] = useState<IntegrationAuthMethod>("smart_oauth2_pkce");
  const [regAuthorizeUrl, setRegAuthorizeUrl] = useState("");
  const [regTokenUrl, setRegTokenUrl] = useState("");
  const [regIssuer, setRegIssuer] = useState("");
  const [regJwksUrl, setRegJwksUrl] = useState("");
  const [regClientId, setRegClientId] = useState("");
  const [regClientSecret, setRegClientSecret] = useState("");
  const [regScopes, setRegScopes] = useState(
    "openid fhirUser offline_access patient/*.read user/*.write",
  );
  const [regRedirectUri, setRegRedirectUri] = useState("http://localhost:3000/integrations/callback");

  // Manual SMART code fallback / inspection state
  const [manualCode, setManualCode] = useState("");
  const [manualState, setManualState] = useState("");

  // Explicit Outbound Transfer state
  const [transferPatientId, setTransferPatientId] = useState("");
  const [transferResourceType, setTransferResourceType] = useState<
    "Bundle" | "Patient" | "Observation" | "DiagnosticReport" | "DocumentReference"
  >("Bundle");
  const [transferBundleType, setTransferBundleType] = useState<
    "transaction" | "collection" | "document"
  >("transaction");
  const [transferTargetResourceId, setTransferTargetResourceId] = useState("");
  const [transferPurpose, setTransferPurpose] = useState("clinical_review");

  const loadDashboard = useCallback(
    async (signal?: AbortSignal) => {
      if (!activeOrgId) {
        return;
      }
      setIsLoading(true);
      try {
        const [intList, txList] = await Promise.all([
          listOrganizationIntegrations(activeOrgId, signal),
          listIntegrationTransfers(activeOrgId, { limit: 25 }, signal),
        ]);
        setIntegrations(intList.items);
        setInboundEnabled(intList.inbound_fhir_writes_enabled);
        setProdInteropActive(intList.production_interoperability_active);
        setTransfers(txList.items);
        setSelectedId((prev) => {
          if (prev && intList.items.some((item) => item.id === prev)) {
            return prev;
          }
          return intList.items[0]?.id ?? "";
        });
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load organization FHIR integrations.",
        );
      } finally {
        setIsLoading(false);
      }
    },
    [activeOrgId],
  );

  useEffect(() => {
    if (isAuthLoading) {
      return;
    }
    if (!user || !activeOrgId) {
      let active = true;
      Promise.resolve().then(() => {
        if (!active) return;
        setIntegrations([]);
        setTransfers([]);
        setSelectedId("");
        setInboundConfigResult(null);
        setStatusMessage(null);
        setErrorMessage(null);
      });
      return () => {
        active = false;
      };
    }
    const controller = new AbortController();
    Promise.resolve().then(() => {
      if (!controller.signal.aborted) {
        setInboundConfigResult(null);
      }
    });
    Promise.all([
      listOrganizationIntegrations(activeOrgId, controller.signal),
      listIntegrationTransfers(activeOrgId, { limit: 25 }, controller.signal),
    ])
      .then(([intList, txList]) => {
        setIntegrations(intList.items);
        setInboundEnabled(intList.inbound_fhir_writes_enabled);
        setProdInteropActive(intList.production_interoperability_active);
        setTransfers(txList.items);
        setSelectedId((prev) => {
          if (prev && intList.items.some((item) => item.id === prev)) {
            return prev;
          }
          return intList.items[0]?.id ?? "";
        });
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load organization FHIR integrations.",
        );
      });
    return () => controller.abort();
  }, [isAuthLoading, user, activeOrgId]);

  const selectedIntegration =
    integrations.find((item) => item.id === selectedId) ?? integrations[0] ?? null;

  const handleFillSandboxPreset = () => {
    setRegName("Local SMART + HAPI FHIR Sandbox (Synthetic Only)");
    setRegEnvType("sandbox");
    setRegIsLocalSandbox(true);
    setRegFhirBaseUrl("http://hapi-fhir:8080/fhir");
    setRegAuthMethod("smart_oauth2_pkce");
    setRegAuthorizeUrl("http://127.0.0.1:8095/authorize");
    setRegTokenUrl("http://smart-sandbox:8095/token");
    setRegIssuer("http://smart-sandbox:8095");
    setRegJwksUrl("http://smart-sandbox:8095/jwks");
    setRegClientId("labsense-sandbox-client");
    setRegClientSecret("labsense-sandbox-secret-change-in-env");
    setRegScopes("openid fhirUser offline_access patient/*.read user/*.write");
    setRegRedirectUri("http://localhost:3000/integrations/callback");
    setShowCreateForm(true);
  };

  const handleRegister = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!activeOrgId) {
      return;
    }
    setIsMutating("register");
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const created = await createOrganizationIntegration(activeOrgId, {
        name: regName.trim(),
        environment_type: regEnvType,
        is_local_sandbox: regIsLocalSandbox,
        fhir_base_url: regFhirBaseUrl.trim(),
        fhir_version: "4.0.1",
        auth_method: regAuthMethod,
        smart_authorize_url: regAuthMethod === "smart_oauth2_pkce" ? regAuthorizeUrl.trim() || null : null,
        smart_token_url: regAuthMethod === "smart_oauth2_pkce" ? regTokenUrl.trim() || null : null,
        smart_issuer: regAuthMethod === "smart_oauth2_pkce" ? regIssuer.trim() || null : null,
        smart_jwks_url: regAuthMethod === "smart_oauth2_pkce" ? regJwksUrl.trim() || null : null,
        smart_client_id: regAuthMethod === "smart_oauth2_pkce" ? regClientId.trim() || null : null,
        smart_client_secret:
          regAuthMethod === "smart_oauth2_pkce" ? regClientSecret.trim() || null : null,
        smart_scopes: regAuthMethod === "smart_oauth2_pkce" ? regScopes.trim() || null : null,
        smart_redirect_uri:
          regAuthMethod === "smart_oauth2_pkce" ? regRedirectUri.trim() || null : null,
      });
      setRegClientSecret("");
      setShowCreateForm(false);
      setSelectedId(created.id);
      setStatusMessage(
        `Registered "${created.name}". Run "Test Connection & Discover" to verify its CapabilityStatement.`,
      );
      await loadDashboard();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Failed to register external FHIR integration.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleDiscover = async (integrationId: string) => {
    if (!activeOrgId) {
      return;
    }
    setIsMutating(`discover:${integrationId}`);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const updated = await discoverOrganizationIntegration(activeOrgId, integrationId);
      setSelectedId(updated.id);
      if (updated.connection_status === "connected" || updated.connection_status === "auth_required") {
        const resCount = updated.capability_statement
          ? updated.capability_statement.resources.length
          : 0;
        setStatusMessage(
          `CapabilityStatement discovered (${updated.capability_statement?.fhir_version ?? updated.fhir_version}, ${resCount} resource types). Status: ${updated.connection_status}.`,
        );
      } else {
        setErrorMessage(
          updated.last_error_message_safe ??
            "External FHIR server did not return a valid CapabilityStatement.",
        );
      }
      await loadDashboard();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Connection discovery failed.",
      );
      await loadDashboard();
    } finally {
      setIsMutating(null);
    }
  };

  const handleLaunchSmart = async (integration: ExternalIntegrationRecord) => {
    if (!activeOrgId) {
      return;
    }
    setIsMutating(`smart:${integration.id}`);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const launch = await initiateSmartAuthorize(activeOrgId, integration.id, {
        redirect_uri: integration.smart_redirect_uri ?? undefined,
      });
      if (typeof window !== "undefined") {
        const parsedAuthUrl = new URL(launch.authorization_url);
        if (parsedAuthUrl.protocol !== "https:" && parsedAuthUrl.protocol !== "http:") {
          throw new Error("Blocked unsafe SMART authorization redirect protocol.");
        }
        window.sessionStorage.setItem(
          SMART_PENDING_STORAGE_KEY,
          JSON.stringify({
            organizationId: activeOrgId,
            integrationId: integration.id,
          }),
        );
        window.location.assign(parsedAuthUrl.toString());
      }
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to initiate SMART App Launch.",
      );
      setIsMutating(null);
    }
  };

  const handleManualCallback = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!activeOrgId || !selectedIntegration) {
      return;
    }
    setIsMutating(`callback:${selectedIntegration.id}`);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const updated = await completeSmartCallback(activeOrgId, selectedIntegration.id, {
        code: manualCode.trim(),
        state: manualState.trim(),
      });
      setManualCode("");
      setManualState("");
      setStatusMessage(
        `SMART OAuth tokens stored server-side cleanly (expires ${formatDateTime(updated.token_expires_at)}).`,
      );
      await loadDashboard();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "SMART OAuth callback verification failed.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleRefreshToken = async (integrationId: string) => {
    if (!activeOrgId) {
      return;
    }
    setIsMutating(`refresh:${integrationId}`);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const updated = await refreshIntegrationToken(activeOrgId, integrationId);
      setStatusMessage(
        `SMART access token refreshed (expires ${formatDateTime(updated.token_expires_at)}).`,
      );
      await loadDashboard();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Token refresh failed.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleRevokeTokens = async (integrationId: string) => {
    if (!activeOrgId) {
      return;
    }
    setIsMutating(`revoke:${integrationId}`);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await revokeIntegrationToken(activeOrgId, integrationId);
      setStatusMessage("Stored SMART tokens were wiped and the connection is disconnected.");
      await loadDashboard();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to revoke SMART tokens.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleConfigureInbound = async (
    integrationId: string,
    enabled: boolean,
    rotateSigningSecret = false,
  ) => {
    if (!activeOrgId) {
      return;
    }
    setIsMutating(`inbound:${integrationId}`);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const cfg = await configureInboundIntegration(activeOrgId, integrationId, {
        enabled,
        rotate_signing_secret: rotateSigningSecret,
      });
      setInboundConfigResult(cfg);
      setStatusMessage(
        enabled
          ? "Inbound FHIR quarantine ingestion enabled for this integration."
          : "Inbound FHIR ingestion disabled for this integration.",
      );
      await loadDashboard();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to configure inbound FHIR.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleQueueTransfer = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!activeOrgId || !selectedIntegration) {
      return;
    }
    const cleanPatient = transferPatientId.trim();
    if (!UUID_PATTERN.test(cleanPatient)) {
      setErrorMessage("Enter a valid consented patient UUID before queuing an outbound transfer.");
      return;
    }
    if (
      transferResourceType !== "Patient" &&
      transferResourceType !== "Bundle" &&
      !UUID_PATTERN.test(transferTargetResourceId.trim())
    ) {
      setErrorMessage(
        `Enter a valid ${transferResourceType} UUID for target resource transfer.`,
      );
      return;
    }

    setIsMutating("transfer");
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const job = await queueOutboundFhirTransfer(
        activeOrgId,
        selectedIntegration.id,
        cleanPatient,
        {
          resource_type: transferResourceType,
          bundle_type: transferResourceType === "Bundle" ? transferBundleType : null,
          target_resource_id:
            transferResourceType !== "Patient" && transferResourceType !== "Bundle"
              ? transferTargetResourceId.trim()
              : null,
          purpose: transferPurpose.trim() || "clinical_review",
        },
      );
      setStatusMessage(
        `Queued explicit outbound ${job.resource_type} transfer (${job.transfer_identifier}). Worker verifies active patient consent before transmission.`,
      );
      await loadDashboard();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to queue outbound FHIR transfer.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  if (isAuthLoading) {
    return (
      <div className="flex min-h-[260px] items-center justify-center text-sm text-slate-600">
        <Loader2 className="mr-2 h-4 w-4 animate-spin" />
        Loading external integration workspace...
      </div>
    );
  }

  if (!user) {
    return (
      <SectionCard title="Sign in required">
        <p className="text-sm text-slate-600">
          Please sign in with an authorized clinical or organization admin account to manage
          organization-scoped external FHIR integrations.
        </p>
        <div className="mt-4">
          <Link
            href="/login"
            className="inline-flex items-center rounded-lg bg-clinical-600 px-4 py-2 text-sm font-medium text-white hover:bg-clinical-700"
          >
            Go to sign in
          </Link>
        </div>
      </SectionCard>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <div className="flex items-center gap-2">
            <Network className="h-5 w-5 text-clinical-600" />
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">
              External FHIR Integrations & SMART Sandbox
            </h1>
          </div>
          <p className="mt-1 text-sm text-slate-600">
            Configure organization-scoped HL7 FHIR R4 servers, verify SMART on FHIR OAuth 2.0
            + PKCE connections, inspect CapabilityStatements, and queue consent-checked outbound
            transfers.
          </p>
        </div>
        {activeOrgId && (
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={handleFillSandboxPreset}
              className="inline-flex items-center gap-1.5 rounded-lg border border-clinical-200 bg-clinical-50 px-3 py-2 text-xs font-semibold text-clinical-800 hover:bg-clinical-100"
            >
              <Plus className="h-3.5 w-3.5" />
              Fill Local Sandbox Preset
            </button>
            <button
              type="button"
              onClick={() => setShowCreateForm((v) => !v)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-clinical-600 px-3 py-2 text-xs font-semibold text-white hover:bg-clinical-700"
            >
              <Plus className="h-3.5 w-3.5" />
              {showCreateForm ? "Close Form" : "Register Integration"}
            </button>
          </div>
        )}
      </div>

      <SyntheticNotice />

      <div className="grid gap-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-900 sm:grid-cols-2">
        <div className="flex items-start gap-2">
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <div>
            <p className="font-semibold">Architecture & Sandbox Boundaries</p>
            <p className="mt-0.5">
              Integrations marked <span className="font-semibold">Local Sandbox</span> connect
              only to isolated development containers. Do not enter real patient records or
              production hospital credentials.
            </p>
          </div>
        </div>
        <div className="flex items-start gap-2">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <div>
            <p className="font-semibold">Safety Guarantees</p>
            <p className="mt-0.5">
              Inbound FHIR writes enabled:{" "}
              <span className="font-mono font-semibold">
                {inboundEnabled ? "true" : "false"}
              </span>{" "}
              &middot; Production interoperability active:{" "}
              <span className="font-mono font-semibold">
                {prodInteropActive ? "true" : "false"}
              </span>{" "}
              &middot; Explicit active patient consent is required on every outbound transfer.
            </p>
          </div>
        </div>
      </div>

      {!activeOrgId && (
        <SectionCard title="Select an organization">
          <p className="text-sm text-slate-600">
            External FHIR integrations are strictly organization-scoped. Select an active
            organization in the header switcher to inspect or register integrations.
          </p>
        </SectionCard>
      )}

      {errorMessage && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{errorMessage}</span>
        </div>
      )}

      {statusMessage && (
        <div className="flex items-start gap-2 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{statusMessage}</span>
        </div>
      )}

      {activeOrgId && showCreateForm && (
        <SectionCard
          title="Register External FHIR Integration"
          subtitle="SSRF protections reject localhost, private networks, metadata IPs, and non-HTTPS endpoints unless explicitly allowlisted as an isolated local sandbox."
        >
          <form onSubmit={handleRegister} className="grid gap-4 sm:grid-cols-2">
            <div>
              <label className="block text-xs font-semibold text-slate-700">
                Integration Name
              </label>
              <input
                required
                value={regName}
                onChange={(e) => setRegName(e.target.value)}
                placeholder="Regional LIS Sandbox"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-semibold text-slate-700">
                  Environment
                </label>
                <select
                  value={regEnvType}
                  onChange={(e) =>
                    setRegEnvType(e.target.value as IntegrationEnvironmentType)
                  }
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                >
                  <option value="sandbox">sandbox</option>
                  <option value="staging_partner">staging_partner</option>
                  <option value="production_candidate">production_candidate</option>
                </select>
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700">
                  Auth Method
                </label>
                <select
                  value={regAuthMethod}
                  onChange={(e) => setRegAuthMethod(e.target.value as IntegrationAuthMethod)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                >
                  <option value="smart_oauth2_pkce">smart_oauth2_pkce (PKCE S256)</option>
                  <option value="none">none (open test sandbox)</option>
                </select>
              </div>
            </div>

            <div className="sm:col-span-2">
              <label className="block text-xs font-semibold text-slate-700">
                FHIR R4 Base URL
              </label>
              <input
                required
                value={regFhirBaseUrl}
                onChange={(e) => setRegFhirBaseUrl(e.target.value)}
                placeholder="https://fhir.example.org/r4"
                className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-sm"
              />
            </div>

            <label className="flex items-center gap-2 text-xs font-medium text-slate-700 sm:col-span-2">
              <input
                type="checkbox"
                checked={regIsLocalSandbox}
                onChange={(e) => setRegIsLocalSandbox(e.target.checked)}
              />
              Isolated Local Development Sandbox (clearly labeled; rejected in staging/prod)
            </label>

            {regAuthMethod === "smart_oauth2_pkce" && (
              <>
                <div>
                  <label className="block text-xs font-semibold text-slate-700">
                    SMART Authorize URL
                  </label>
                  <input
                    required
                    value={regAuthorizeUrl}
                    onChange={(e) => setRegAuthorizeUrl(e.target.value)}
                    placeholder="http://127.0.0.1:8095/authorize"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700">
                    SMART Token URL
                  </label>
                  <input
                    required
                    value={regTokenUrl}
                    onChange={(e) => setRegTokenUrl(e.target.value)}
                    placeholder="http://smart-sandbox:8095/token"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700">
                    OIDC Issuer (optional)
                  </label>
                  <input
                    value={regIssuer}
                    onChange={(e) => setRegIssuer(e.target.value)}
                    placeholder="http://smart-sandbox:8095"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700">
                    OIDC JWKS URL (optional)
                  </label>
                  <input
                    value={regJwksUrl}
                    onChange={(e) => setRegJwksUrl(e.target.value)}
                    placeholder="http://smart-sandbox:8095/jwks"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700">
                    SMART Client ID
                  </label>
                  <input
                    required
                    value={regClientId}
                    onChange={(e) => setRegClientId(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700">
                    Client Secret (encrypted server-side; write-only)
                  </label>
                  <input
                    type="password"
                    value={regClientSecret}
                    onChange={(e) => setRegClientSecret(e.target.value)}
                    placeholder="Leave blank for public PKCE client"
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700">
                    Allowed Redirect URI
                  </label>
                  <input
                    value={regRedirectUri}
                    onChange={(e) => setRegRedirectUri(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                  />
                </div>
                <div>
                  <label className="block text-xs font-semibold text-slate-700">
                    SMART Scopes
                  </label>
                  <input
                    value={regScopes}
                    onChange={(e) => setRegScopes(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                  />
                </div>
              </>
            )}

            <div className="flex justify-end gap-2 sm:col-span-2">
              <button
                type="submit"
                disabled={isMutating === "register"}
                className="inline-flex items-center gap-2 rounded-lg bg-clinical-600 px-4 py-2 text-sm font-semibold text-white hover:bg-clinical-700 disabled:opacity-60"
              >
                {isMutating === "register" && <Loader2 className="h-4 w-4 animate-spin" />}
                Save Integration
              </button>
            </div>
          </form>
        </SectionCard>
      )}

      {activeOrgId && (
        <div className="grid gap-6 lg:grid-cols-12">
          <div className="space-y-4 lg:col-span-5">
            <SectionCard
              title="Configured Integrations"
              subtitle={
                isLoading
                  ? "Refreshing..."
                  : `${integrations.length} organization-scoped integration(s)`
              }
            >
              {integrations.length === 0 ? (
                <p className="text-sm text-slate-500">
                  No external FHIR integrations configured for this organization yet.
                </p>
              ) : (
                <div className="space-y-3">
                  {integrations.map((item) => {
                    const isSelected = selectedIntegration?.id === item.id;
                    return (
                      <div
                        key={item.id}
                        onClick={() => setSelectedId(item.id)}
                        className={`cursor-pointer rounded-xl border p-3.5 transition ${
                          isSelected
                            ? "border-clinical-500 bg-clinical-50/40 ring-1 ring-clinical-500"
                            : "border-slate-200 hover:border-slate-300"
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <p className="text-sm font-semibold text-slate-900">{item.name}</p>
                            <p className="mt-0.5 break-all font-mono text-xs text-slate-500">
                              {item.fhir_base_url}
                            </p>
                          </div>
                          <Badge variant={getConnectionBadgeVariant(item.connection_status)}>
                            {item.connection_status}
                          </Badge>
                        </div>

                        <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
                          <Badge variant="neutral">FHIR {item.fhir_version}</Badge>
                          <Badge variant={item.is_local_sandbox ? "warning" : "neutral"}>
                            {item.is_local_sandbox ? "Local Sandbox" : item.environment_type}
                          </Badge>
                          <Badge variant="neutral">{item.auth_method}</Badge>
                          {item.auth_method === "smart_oauth2_pkce" && (
                            <Badge
                              variant={
                                item.has_active_token && !item.is_token_expired
                                  ? "normal"
                                  : "warning"
                              }
                            >
                              {item.has_active_token && !item.is_token_expired
                                ? "SMART Token Active"
                                : "Token Needed"}
                            </Badge>
                          )}
                        </div>

                        <div className="mt-2 text-xs text-slate-500">
                          Last verified check: {formatDateTime(item.last_successful_health_check_at)}
                        </div>

                        {item.last_error_code && (
                          <div className="mt-2 rounded-lg bg-rose-50 px-2.5 py-1.5 text-xs text-rose-700">
                            <span className="font-mono font-semibold">{item.last_error_code}:</span>{" "}
                            {item.last_error_message_safe}
                          </div>
                        )}

                        <div className="mt-3 flex flex-wrap gap-2">
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              void handleDiscover(item.id);
                            }}
                            disabled={isMutating === `discover:${item.id}`}
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                          >
                            {isMutating === `discover:${item.id}` ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : (
                              <Activity className="h-3 w-3" />
                            )}
                            Test Connection & Discover
                          </button>

                          {item.auth_method === "smart_oauth2_pkce" && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleLaunchSmart(item);
                              }}
                              disabled={isMutating === `smart:${item.id}`}
                              className="inline-flex items-center gap-1 rounded-lg bg-clinical-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-clinical-700 disabled:opacity-50"
                            >
                              <KeyRound className="h-3 w-3" />
                              Authorize SMART
                            </button>
                          )}

                          {item.has_refresh_token && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleRefreshToken(item.id);
                              }}
                              disabled={isMutating === `refresh:${item.id}`}
                              className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                            >
                              <RefreshCw className="h-3 w-3" />
                              Refresh
                            </button>
                          )}

                          {(item.has_active_token || item.has_refresh_token) && (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleRevokeTokens(item.id);
                              }}
                              disabled={isMutating === `revoke:${item.id}`}
                              className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-100"
                            >
                              <Trash2 className="h-3 w-3" />
                              Revoke
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </SectionCard>
          </div>

          <div className="space-y-6 lg:col-span-7">
            {selectedIntegration ? (
              <>
                <SectionCard
                  title={`Capabilities & Server Profile — ${selectedIntegration.name}`}
                  subtitle={
                    selectedIntegration.capability_checked_at
                      ? `Discovered at ${formatDateTime(selectedIntegration.capability_checked_at)}`
                      : "Click Test Connection & Discover to inspect the external server CapabilityStatement."
                  }
                >
                  {selectedIntegration.capability_statement ? (
                    <div className="space-y-4">
                      <div className="grid gap-3 rounded-lg bg-slate-50 p-3 text-xs sm:grid-cols-3">
                        <div>
                          <span className="text-slate-500">FHIR Version</span>
                          <p className="font-mono font-semibold text-slate-900">
                            {selectedIntegration.capability_statement.fhir_version}
                          </p>
                        </div>
                        <div>
                          <span className="text-slate-500">Software</span>
                          <p className="font-semibold text-slate-900">
                            {selectedIntegration.capability_statement.software_name ?? "Unspecified"}{" "}
                            {selectedIntegration.capability_statement.software_version ?? ""}
                          </p>
                        </div>
                        <div>
                          <span className="text-slate-500">System Interactions</span>
                          <p className="font-mono text-slate-900">
                            {selectedIntegration.capability_statement.system_interactions.join(
                              ", ",
                            ) || "None advertised"}
                          </p>
                        </div>
                      </div>

                      {(selectedIntegration.capability_statement.instantiates?.length ?? 0) > 0 && (
                        <div>
                          <p className="text-xs font-semibold text-slate-700">
                            Implementation Guides / Profiles
                          </p>
                          <div className="mt-1 flex flex-wrap gap-1.5">
                            {(selectedIntegration.capability_statement.instantiates ?? []).map(
                              (ig) => (
                                <Badge key={ig} variant="neutral">
                                  {ig}
                                </Badge>
                              ),
                            )}
                          </div>
                        </div>
                      )}

                      <div>
                        <p className="mb-2 text-xs font-semibold text-slate-700">
                          Supported Resources & Operations (
                          {selectedIntegration.capability_statement.resources.length}
                          )
                        </p>
                        <div className="max-h-56 overflow-y-auto rounded-lg border border-slate-200">
                          <table className="w-full text-left text-xs">
                            <thead className="bg-slate-50 text-slate-600">
                              <tr>
                                <th className="px-3 py-2">Resource</th>
                                <th className="px-3 py-2">Interactions</th>
                                <th className="px-3 py-2">Search Params / Ops</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-slate-100">
                              {selectedIntegration.capability_statement.resources.map((res) => (
                                <tr key={res.type}>
                                  <td className="px-3 py-2 font-mono font-semibold text-slate-900">
                                    {res.type}
                                  </td>
                                  <td className="px-3 py-2 font-mono text-slate-700">
                                    {res.interactions.join(", ") || "—"}
                                  </td>
                                  <td className="px-3 py-2 font-mono text-slate-500">
                                    {res.search_params.slice(0, 6).join(", ")}
                                    {res.search_params.length > 6 ? "…" : ""}
                                    {res.operations.length > 0 && (
                                      <span className="ml-1 text-clinical-700">
                                        ({res.operations.join(", ")})
                                      </span>
                                    )}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      </div>
                    </div>
                  ) : (
                    <p className="text-sm text-slate-500">
                      No CapabilityStatement cached yet.
                    </p>
                  )}

                  {selectedIntegration.auth_method === "smart_oauth2_pkce" && (
                    <form
                      onSubmit={handleManualCallback}
                      className="mt-4 grid gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 sm:grid-cols-3"
                    >
                      <div className="sm:col-span-3">
                        <p className="text-xs font-semibold text-slate-700">
                          SMART Authorization Code Callback Completion (CLI / Manual Fallback)
                        </p>
                      </div>
                      <input
                        value={manualCode}
                        onChange={(e) => setManualCode(e.target.value)}
                        placeholder="Authorization code"
                        className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs"
                      />
                      <input
                        value={manualState}
                        onChange={(e) => setManualState(e.target.value)}
                        placeholder="CSRF state"
                        className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs"
                      />
                      <button
                        type="submit"
                        disabled={!manualCode || !manualState}
                        className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-900 disabled:opacity-50"
                      >
                        Exchange Code
                      </button>
                    </form>
                  )}
                </SectionCard>

                <SectionCard
                  title="Controlled Inbound FHIR Quarantine"
                  subtitle="External submissions stay quarantined & encrypted until a clinician verifies patient identity, consent, and clinical approval."
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="space-y-1 text-xs text-slate-600">
                      <p>
                        Status:{" "}
                        <Badge variant={selectedIntegration.inbound_enabled ? "normal" : "neutral"}>
                          {selectedIntegration.inbound_enabled ? "Inbound Enabled" : "Inbound Disabled"}
                        </Badge>
                        {selectedIntegration.has_inbound_signing_secret && (
                          <span className="ml-2 font-mono text-emerald-700">
                            HMAC-SHA256 secret configured
                          </span>
                        )}
                      </p>
                      <p className="font-mono text-[11px] text-slate-500">
                        POST /api/v1/organizations/{selectedIntegration.organization_id}/integrations/
                        {selectedIntegration.id}/inbound
                      </p>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        onClick={() =>
                          void handleConfigureInbound(
                            selectedIntegration.id,
                            !selectedIntegration.inbound_enabled,
                            false,
                          )
                        }
                        disabled={isMutating === `inbound:${selectedIntegration.id}`}
                        className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        {selectedIntegration.inbound_enabled ? "Disable Inbound" : "Enable Inbound"}
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          void handleConfigureInbound(selectedIntegration.id, true, true)
                        }
                        disabled={isMutating === `inbound:${selectedIntegration.id}`}
                        className="rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-900 disabled:opacity-50"
                      >
                        {selectedIntegration.has_inbound_signing_secret
                          ? "Rotate HMAC Secret"
                          : "Enable & Generate Secret"}
                      </button>
                      <Link
                        href="/inbound"
                        className="inline-flex items-center gap-1 rounded-lg bg-clinical-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-clinical-700"
                      >
                        <ShieldAlert className="h-3.5 w-3.5" />
                        Open Quarantine Queue
                      </Link>
                    </div>
                  </div>
                  {inboundConfigResult?.integration_id === selectedIntegration.id &&
                    inboundConfigResult.inbound_signing_secret_once && (
                      <div className="mt-3 rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950">
                        <p className="font-semibold">
                          One-Time HMAC Signing Secret (copy now — encrypted server-side and never shown again):
                        </p>
                        <code className="mt-1 block break-all rounded bg-white px-2 py-1 font-mono text-[11px] text-slate-900">
                          {inboundConfigResult.inbound_signing_secret_once}
                        </code>
                      </div>
                    )}
                </SectionCard>

                <SectionCard
                  title="Explicit Outbound FHIR Transfer"
                  subtitle="Authorized transfers run asynchronously via Celery + Redis with opaque IDs and re-verify active patient consent before remote transmission."
                >
                  <form onSubmit={handleQueueTransfer} className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <label className="block text-xs font-semibold text-slate-700">
                        Consented Patient UUID
                      </label>
                      <input
                        required
                        value={transferPatientId}
                        onChange={(e) => setTransferPatientId(e.target.value)}
                        placeholder="00000000-0000-0000-0000-000000000000"
                        className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                      />
                    </div>
                    <div>
                      <label className="block text-xs font-semibold text-slate-700">
                        FHIR Resource Type
                      </label>
                      <select
                        value={transferResourceType}
                        onChange={(e) =>
                          setTransferResourceType(
                            e.target.value as
                              | "Bundle"
                              | "Patient"
                              | "Observation"
                              | "DiagnosticReport"
                              | "DocumentReference",
                          )
                        }
                        className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                      >
                        <option value="Bundle">Bundle</option>
                        <option value="Patient">Patient</option>
                        <option value="Observation">Observation</option>
                        <option value="DiagnosticReport">DiagnosticReport</option>
                        <option value="DocumentReference">DocumentReference</option>
                      </select>
                    </div>

                    {transferResourceType === "Bundle" ? (
                      <div>
                        <label className="block text-xs font-semibold text-slate-700">
                          Bundle Type
                        </label>
                        <select
                          value={transferBundleType}
                          onChange={(e) =>
                            setTransferBundleType(
                              e.target.value as "transaction" | "collection" | "document",
                            )
                          }
                          className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                        >
                          <option value="transaction">transaction</option>
                          <option value="collection">collection</option>
                          <option value="document">document</option>
                        </select>
                      </div>
                    ) : transferResourceType !== "Patient" ? (
                      <div>
                        <label className="block text-xs font-semibold text-slate-700">
                          Target {transferResourceType} UUID
                        </label>
                        <input
                          required
                          value={transferTargetResourceId}
                          onChange={(e) => setTransferTargetResourceId(e.target.value)}
                          placeholder="Source LabSense record UUID"
                          className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                        />
                      </div>
                    ) : null}

                    <div>
                      <label className="block text-xs font-semibold text-slate-700">
                        Authorized Purpose
                      </label>
                      <input
                        value={transferPurpose}
                        onChange={(e) => setTransferPurpose(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                      />
                    </div>

                    <div className="flex justify-end sm:col-span-2">
                      <button
                        type="submit"
                        disabled={isMutating === "transfer"}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-clinical-600 px-4 py-2 text-sm font-semibold text-white hover:bg-clinical-700 disabled:opacity-60"
                      >
                        {isMutating === "transfer" ? (
                          <Loader2 className="h-4 w-4 animate-spin" />
                        ) : (
                          <Send className="h-4 w-4" />
                        )}
                        Queue Outbound Transfer
                      </button>
                    </div>
                  </form>
                </SectionCard>

                <SectionCard
                  title="Outbound Transfer & Error History"
                  subtitle="Non-PHI transfer audit history (FHIR payloads are never stored here)"
                >
                  {transfers.length === 0 ? (
                    <p className="text-sm text-slate-500">No outbound transfers queued yet.</p>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full text-left text-xs">
                        <thead className="bg-slate-50 text-slate-600">
                          <tr>
                            <th className="px-3 py-2">Transfer ID</th>
                            <th className="px-3 py-2">Resource</th>
                            <th className="px-3 py-2">Status</th>
                            <th className="px-3 py-2">Remote HTTP</th>
                            <th className="px-3 py-2">Error / Retries</th>
                            <th className="px-3 py-2">Queued</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {transfers.map((tx) => (
                            <tr key={tx.id}>
                              <td className="px-3 py-2 font-mono text-slate-900">
                                {tx.transfer_identifier}
                              </td>
                              <td className="px-3 py-2 text-slate-700">
                                {tx.resource_type}
                                {tx.bundle_type ? ` (${tx.bundle_type})` : ""}
                              </td>
                              <td className="px-3 py-2">
                                <Badge variant={getTransferBadgeVariant(tx.status)}>
                                  {tx.status}
                                </Badge>
                              </td>
                              <td className="px-3 py-2 font-mono text-slate-600">
                                {tx.remote_status_code ?? "—"}
                              </td>
                              <td className="px-3 py-2 text-slate-600">
                                {tx.last_error_category ? (
                                  <span className="text-rose-700">
                                    {tx.last_error_category}: {tx.last_error_message_safe}
                                  </span>
                                ) : (
                                  <span>
                                    Attempts {tx.attempt_count}/{tx.max_retries}
                                  </span>
                                )}
                              </td>
                              <td className="px-3 py-2 text-slate-500">
                                {formatDateTime(tx.queued_at)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </SectionCard>
              </>
            ) : (
              <SectionCard title="Select or register an integration">
                <p className="text-sm text-slate-600">
                  Choose a configured FHIR integration on the left or register a new external
                  endpoint or isolated local sandbox above.
                </p>
              </SectionCard>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export default function IntegrationsPage() {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-[240px] items-center justify-center text-sm text-slate-600">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          Loading integrations...
        </div>
      }
    >
      <IntegrationsDashboardContent />
    </Suspense>
  );
}
