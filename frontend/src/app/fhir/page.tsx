"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  ArrowLeftRight,
  CheckCircle2,
  Download,
  FileCode2,
  Loader2,
  ShieldAlert,
  ShieldCheck,
} from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import {
  ApiRequestError,
  fetchFhirCapabilities,
  fetchFhirSingleResource,
  fetchMyFhirBundle,
  fetchPatientFhirBundle,
  listMyFhirExports,
  listPatientFhirExports,
  validateFhirResource,
} from "@/lib/api";
import type {
  FhirCapabilitiesRecord,
  FhirExportEnvelopeRecord,
  FhirExportRecord,
  FhirResourceJson,
  FhirValidationRecord,
} from "@/types/labsense";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function triggerJsonDownload(payload: unknown, filename: string): void {
  const blob = new Blob([JSON.stringify(payload, null, 2)], {
    type: "application/fhir+json",
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

function getValidationBadgeVariant(
  status: string,
): "normal" | "warning" | "alert" | "neutral" {
  if (status === "valid") {
    return "normal";
  }
  if (status === "valid_with_warnings") {
    return "warning";
  }
  if (status === "invalid") {
    return "alert";
  }
  return "neutral";
}

function FhirWorkspaceContent() {
  const { user, activeOrganization, isLoading: isAuthLoading } = useTenantContext();
  const searchParams = useSearchParams();
  const rawPatientParam = searchParams.get("patientId")?.trim() ?? "";
  const initialPatientId = UUID_PATTERN.test(rawPatientParam) ? rawPatientParam : "";

  const [capabilities, setCapabilities] = useState<FhirCapabilitiesRecord | null>(null);
  const [patientIdInput, setPatientIdInput] = useState(initialPatientId);
  const [loadedPatientId, setLoadedPatientId] = useState(initialPatientId);
  const [bundleType, setBundleType] = useState<"collection" | "document" | "transaction">(
    "collection",
  );
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [includeDocuments, setIncludeDocuments] = useState(true);
  const [includeConsents, setIncludeConsents] = useState(true);

  const [envelope, setEnvelope] = useState<FhirExportEnvelopeRecord | null>(null);
  const [history, setHistory] = useState<FhirExportRecord[]>([]);
  const [selectedResourceFilter, setSelectedResourceFilter] = useState<string>("ALL");
  const [selectedPreviewKey, setSelectedPreviewKey] = useState<string>("BUNDLE");
  const [standaloneValidation, setStandaloneValidation] = useState<FhirValidationRecord | null>(
    null,
  );
  const [customJsonInput, setCustomJsonInput] = useState("");
  const [isLoadingBundle, setIsLoadingBundle] = useState(false);
  const [isValidating, setIsValidating] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  const isPatientUser = user?.role === "patient";
  const activeOrgId = activeOrganization?.id ?? null;
  const hasInvalidDateRange = Boolean(startDate && endDate && startDate > endDate);

  useEffect(() => {
    if (!user) {
      if (isAuthLoading) {
        return;
      }
      let active = true;
      Promise.resolve().then(() => {
        if (!active) return;
        setCapabilities(null);
        setEnvelope(null);
        setHistory([]);
        setLoadedPatientId("");
        setErrorMessage(null);
      });
      return () => {
        active = false;
      };
    }
    const controller = new AbortController();
    fetchFhirCapabilities(controller.signal)
      .then((cap) => setCapabilities(cap))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load FHIR server capabilities.",
        );
      });
    return () => controller.abort();
  }, [isAuthLoading, user]);

  const refreshHistory = useCallback(
    async (patientTarget: string, signal?: AbortSignal) => {
      try {
        const res = isPatientUser
          ? await listMyFhirExports({ limit: 15, organizationId: activeOrgId }, signal)
          : await listPatientFhirExports(
              patientTarget,
              { limit: 15, organizationId: activeOrgId },
              signal,
            );
        setHistory(res.items);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setHistory([]);
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load FHIR export history.",
        );
      }
    },
    [isPatientUser, activeOrgId],
  );

  useEffect(() => {
    if (!user) {
      return;
    }
    if (!isPatientUser && !loadedPatientId) {
      return;
    }
    const controller = new AbortController();
    const request = isPatientUser
      ? listMyFhirExports({ limit: 15, organizationId: activeOrgId }, controller.signal)
      : listPatientFhirExports(
          loadedPatientId,
          { limit: 15, organizationId: activeOrgId },
          controller.signal,
        );
    request
      .then((res) => setHistory(res.items))
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setHistory([]);
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load FHIR export history.",
        );
      });
    return () => controller.abort();
  }, [user, isPatientUser, loadedPatientId, activeOrgId]);

  const handleExportBundle = async () => {
    if (!user) {
      return;
    }
    if (!isPatientUser && !UUID_PATTERN.test(loadedPatientId || patientIdInput.trim())) {
      setErrorMessage("Enter a valid consented patient UUID before exporting FHIR resources.");
      return;
    }
    if (hasInvalidDateRange) {
      setErrorMessage("Start date cannot be later than end date.");
      return;
    }

    const effectivePatientId = loadedPatientId || patientIdInput.trim();
    if (!isPatientUser && effectivePatientId !== loadedPatientId) {
      setLoadedPatientId(effectivePatientId);
    }

    setIsLoadingBundle(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const result = isPatientUser
        ? await fetchMyFhirBundle({
            bundleType,
            startDate: startDate || undefined,
            endDate: endDate || undefined,
            includeDocuments,
            includeConsents,
            organizationId: activeOrgId,
          })
        : await fetchPatientFhirBundle(effectivePatientId, {
            bundleType,
            startDate: startDate || undefined,
            endDate: endDate || undefined,
            includeDocuments,
            includeConsents,
            organizationId: activeOrgId,
          });
      setEnvelope(result);
      setStandaloneValidation(result.validation);
      setSelectedResourceFilter("ALL");
      setSelectedPreviewKey("BUNDLE");
      setCustomJsonInput(JSON.stringify(result.fhir_payload, null, 2));
      setStatusMessage(
        `Exported FHIR R4 ${result.export_record.bundle_type ?? "collection"} Bundle (${result.export_record.resource_count} resources, ${result.export_record.observation_count} verified Observations).`,
      );
      await refreshHistory(result.export_record.patient_id);
    } catch (err) {
      setEnvelope(null);
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to export HL7 FHIR R4 Bundle for this patient.",
      );
    } finally {
      setIsLoadingBundle(false);
    }
  };

  const handleFetchSingleResource = async (res: FhirResourceJson) => {
    if (!envelope) {
      return;
    }
    const targetPatient = envelope.export_record.patient_id;
    const prefix = isPatientUser ? "patients/me" : `patients/${targetPatient}`;
    let pathSegment: string | null = null;
    if (res.resourceType === "Patient") {
      pathSegment = `${prefix}/patient`;
    } else if (res.resourceType === "DiagnosticReport" && res.id) {
      pathSegment = `${prefix}/reports/${res.id}`;
    } else if (res.resourceType === "Observation" && res.id) {
      pathSegment = `${prefix}/observations/${res.id}`;
    } else if (res.resourceType === "DocumentReference" && res.id) {
      pathSegment = `${prefix}/documents/${res.id}`;
    } else if (res.resourceType === "Consent" && res.id) {
      pathSegment = `${prefix}/consents/${res.id}`;
    }
    if (!pathSegment) {
      setSelectedPreviewKey(`${res.resourceType}/${res.id ?? ""}`);
      return;
    }

    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const singleEnv = await fetchFhirSingleResource(pathSegment, activeOrgId);
      setCustomJsonInput(JSON.stringify(singleEnv.fhir_payload, null, 2));
      setStandaloneValidation(singleEnv.validation);
      setSelectedPreviewKey(`${res.resourceType}/${res.id ?? ""}`);
      setStatusMessage(
        `Fetched standalone ${res.resourceType} resource (${singleEnv.export_record.export_identifier}).`,
      );
      await refreshHistory(targetPatient);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : `Failed to export standalone ${res.resourceType} resource.`,
      );
    }
  };

  const handleValidateCustomJson = async () => {
    let parsed: Record<string, unknown>;
    try {
      const candidate = JSON.parse(customJsonInput);
      if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
        setErrorMessage("FHIR JSON payload must be a valid JSON object.");
        return;
      }
      parsed = candidate as Record<string, unknown>;
    } catch {
      setErrorMessage("Invalid JSON syntax in validator input.");
      return;
    }

    setIsValidating(true);
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const patientScope = isPatientUser
        ? (envelope?.export_record.patient_id ?? null)
        : (loadedPatientId || null);
      const result = await validateFhirResource(
        { resource: parsed, patient_id: patientScope },
        activeOrgId,
      );
      setStandaloneValidation(result);
      setStatusMessage(
        `Local R4 validation finished: ${result.status} (${result.error_count} errors, ${result.warning_count} warnings).`,
      );
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to validate FHIR payload.",
      );
    } finally {
      setIsValidating(false);
    }
  };

  const bundleEntries = useMemo(() => {
    return envelope?.fhir_payload.entry ?? [];
  }, [envelope]);

  const resourceCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const entry of bundleEntries) {
      const rt = entry.resource.resourceType;
      counts[rt] = (counts[rt] ?? 0) + 1;
    }
    return counts;
  }, [bundleEntries]);

  const filteredEntries = useMemo(() => {
    if (selectedResourceFilter === "ALL") {
      return bundleEntries;
    }
    return bundleEntries.filter((e) => e.resource.resourceType === selectedResourceFilter);
  }, [bundleEntries, selectedResourceFilter]);

  const activeJsonPreview = useMemo(() => {
    if (customJsonInput.trim()) {
      return customJsonInput;
    }
    return envelope ? JSON.stringify(envelope.fhir_payload, null, 2) : "";
  }, [customJsonInput, envelope]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            HL7 FHIR R4 Interoperability
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Export, inspect, and structurally validate HL7 FHIR R4 (4.0.1) patient records,
            clinician-verified diagnostic reports, observations, consents, and document metadata.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="info">
            <ArrowLeftRight className="h-3.5 w-3.5" aria-hidden="true" />
            FHIR R4 ({capabilities?.fhir_version ?? "4.0.1"})
          </Badge>
          <Badge variant="neutral">
            Local Export Only (No External Server Sync)
          </Badge>
        </div>
      </div>

      {!isAuthLoading && !user ? (
        <div className="space-y-4">
          <SyntheticNotice compact />
          <Card className="p-6">
            <h2 className="text-base font-semibold text-slate-900">
              Sign in for authorized FHIR R4 interoperability
            </h2>
            <p className="mt-1 text-sm text-slate-600">
              HL7 FHIR R4 resource exports enforce strict tenant membership, patient consent,
              verified-result rules, and retention holds. Sign in to export synthetic records.
            </p>
            <div className="mt-4">
              <Link
                href="/login"
                className="inline-flex rounded-lg bg-teal-700 px-4 py-2 text-xs font-medium text-white hover:bg-teal-800"
              >
                Sign In
              </Link>
            </div>
          </Card>
        </div>
      ) : (
        <>
          <Card className="border-blue-200 bg-blue-50/70 p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="space-y-1 text-xs text-slate-700">
                <p className="font-semibold text-slate-900">
                  Standards & Terminology Policy
                </p>
                <p>
                  {capabilities?.terminology_policy ??
                    "Validated LOINC and UCUM codes are emitted strictly from verified catalogue mappings. Unmapped analytes retain raw local labels without guessed codes."}
                </p>
                <p className="text-slate-600">
                  {capabilities?.disclaimer ??
                    "External FHIR server synchronization and inbound FHIR writes are disabled in this deployment."}
                </p>
              </div>
              {capabilities && (
                <div className="flex flex-wrap gap-1.5">
                  {capabilities.supported_resource_types.map((rt) => (
                    <Badge key={rt} variant="neutral">
                      {rt}
                    </Badge>
                  ))}
                </div>
              )}
            </div>
          </Card>

          <Card className="p-5">
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-4">
              {!isPatientUser && (
                <div>
                  <label
                    htmlFor="fhir-patient-id"
                    className="block text-xs font-medium text-slate-700"
                  >
                    Consented Patient UUID
                  </label>
                  <input
                    id="fhir-patient-id"
                    type="text"
                    value={patientIdInput}
                    onChange={(e) => setPatientIdInput(e.target.value)}
                    placeholder="e.g. 550e8400-e29b-41d4-..."
                    className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-900 focus:border-teal-600 focus:outline-none"
                  />
                </div>
              )}

              <div>
                <label
                  htmlFor="fhir-bundle-type"
                  className="block text-xs font-medium text-slate-700"
                >
                  Bundle Type
                </label>
                <select
                  id="fhir-bundle-type"
                  value={bundleType}
                  onChange={(e) =>
                    setBundleType(
                      e.target.value as "collection" | "document" | "transaction",
                    )
                  }
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 focus:border-teal-600 focus:outline-none"
                >
                  <option value="collection">collection (default)</option>
                  <option value="document">document (with Composition)</option>
                  <option value="transaction">transaction (PUT entries)</option>
                </select>
              </div>

              <div>
                <label
                  htmlFor="fhir-start-date"
                  className="block text-xs font-medium text-slate-700"
                >
                  From Date (Optional)
                </label>
                <input
                  id="fhir-start-date"
                  type="date"
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-900"
                />
              </div>

              <div>
                <label
                  htmlFor="fhir-end-date"
                  className="block text-xs font-medium text-slate-700"
                >
                  To Date (Optional)
                </label>
                <input
                  id="fhir-end-date"
                  type="date"
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs text-slate-900"
                />
              </div>
            </div>

            <div className="mt-4 flex flex-wrap items-center justify-between gap-4 border-t border-slate-100 pt-4">
              <div className="flex flex-wrap items-center gap-4 text-xs text-slate-700">
                <label className="inline-flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={includeDocuments}
                    onChange={(e) => setIncludeDocuments(e.target.checked)}
                    className="rounded border-slate-300 text-teal-700"
                  />
                  Include Active DocumentReferences
                </label>
                <label className="inline-flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={includeConsents}
                    onChange={(e) => setIncludeConsents(e.target.checked)}
                    className="rounded border-slate-300 text-teal-700"
                  />
                  Include Consent Resources
                </label>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => void handleExportBundle()}
                  disabled={isLoadingBundle}
                  className="inline-flex items-center gap-2 rounded-lg bg-teal-700 px-4 py-2 text-xs font-medium text-white hover:bg-teal-800 disabled:opacity-60"
                >
                  {isLoadingBundle ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <FileCode2 className="h-3.5 w-3.5" />
                  )}
                  Export FHIR R4 Bundle
                </button>

                {envelope && (
                  <button
                    type="button"
                    onClick={() =>
                      triggerJsonDownload(
                        envelope.fhir_payload,
                        `labsense-fhir-bundle-${envelope.export_record.patient_id}.fhir.json`,
                      )
                    }
                    className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <Download className="h-3.5 w-3.5" />
                    Download JSON
                  </button>
                )}
              </div>
            </div>
          </Card>

          {errorMessage && (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-xl border border-rose-200 bg-rose-50 p-4 text-xs text-rose-800"
            >
              <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{errorMessage}</span>
            </div>
          )}

          {statusMessage && (
            <div className="flex items-start gap-2.5 rounded-xl border border-teal-200 bg-teal-50 p-4 text-xs text-teal-900">
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{statusMessage}</span>
            </div>
          )}

          {standaloneValidation && (
            <Card className="p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-teal-700" />
                  <h2 className="text-sm font-semibold text-slate-900">
                    Structural FHIR R4 Validation Results
                  </h2>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={getValidationBadgeVariant(standaloneValidation.status)}>
                    {standaloneValidation.status.replaceAll("_", " ")}
                  </Badge>
                  <Badge
                    variant={
                      (standaloneValidation.structurally_valid ?? standaloneValidation.valid)
                        ? "normal"
                        : "alert"
                    }
                  >
                    {(standaloneValidation.structurally_valid ?? standaloneValidation.valid)
                      ? "Structurally Valid"
                      : "Structurally Invalid"}
                  </Badge>
                  <Badge
                    variant={
                      (standaloneValidation.fhir_conformant ?? standaloneValidation.valid)
                        ? "info"
                        : "alert"
                    }
                  >
                    {(standaloneValidation.fhir_conformant ?? standaloneValidation.valid)
                      ? "FHIR-Conformant (Local R4)"
                      : "Non-Conformant"}
                  </Badge>
                  <Badge variant="normal">
                    Terminology Mapped: {standaloneValidation.terminology_mapped_count ?? 0}
                  </Badge>
                  <Badge variant="warning">
                    Terminology Unmapped: {standaloneValidation.unmapped_terminology_count}
                  </Badge>
                  {envelope && (
                    <Badge variant="info">
                      Exported Locally
                    </Badge>
                  )}
                  <Badge
                    variant={
                      standaloneValidation.external_server_accepted === true
                        ? "normal"
                        : "neutral"
                    }
                  >
                    {standaloneValidation.external_server_accepted === true
                      ? "Accepted by External FHIR Server"
                      : "External Server: Not Submitted"}
                  </Badge>
                </div>
              </div>
              {standaloneValidation.schema_validation_engine && (
                <p className="mt-2 text-[11px] text-slate-500">
                  Engine: {standaloneValidation.schema_validation_engine}
                </p>
              )}

              {standaloneValidation.issues.length > 0 ? (
                <div className="mt-4 space-y-2">
                  {standaloneValidation.issues.map((issue, idx) => (
                    <div
                      key={`${issue.code}-${issue.location}-${idx}`}
                      className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge
                          variant={
                            issue.severity === "error"
                              ? "alert"
                              : issue.severity === "warning"
                                ? "warning"
                                : "info"
                          }
                        >
                          {issue.severity}
                        </Badge>
                        <span className="font-mono text-[11px] font-medium text-slate-800">
                          {issue.code}
                        </span>
                        <span className="font-mono text-[11px] text-slate-500">
                          {issue.location}
                        </span>
                      </div>
                      <p className="mt-1 text-slate-700">{issue.details}</p>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="mt-3 text-xs text-teal-800">
                  All structural FHIR R4 checks, reference links, and LOINC/UCUM rules passed
                  with zero errors or warnings.
                </p>
              )}
            </Card>
          )}

          {envelope && envelope.terminology_issues.length > 0 && (
            <Card className="border-amber-200 bg-amber-50/60 p-5">
              <div className="flex items-center gap-2">
                <AlertTriangle className="h-4 w-4 text-amber-700" />
                <h2 className="text-sm font-semibold text-slate-900">
                  Unmapped Terminology Transparency ({envelope.terminology_issues.length})
                </h2>
              </div>
              <p className="mt-1 text-xs text-slate-600">
                These verified observations omit LOINC codings rather than guessing unverified
                standard codes. Original lab labels are preserved verbatim.
              </p>
              <div className="mt-3 space-y-2">
                {envelope.terminology_issues.map((item) => (
                  <div
                    key={`${item.resource_id}-${item.code}`}
                    className="rounded-lg border border-amber-200 bg-white px-3 py-2 text-xs"
                  >
                    <span className="font-medium text-slate-900">{item.raw_label}</span>{" "}
                    <span className="font-mono text-[11px] text-amber-800">
                      ({item.code})
                    </span>
                    <p className="mt-0.5 text-slate-600">{item.reason}</p>
                  </div>
                ))}
              </div>
            </Card>
          )}

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
            <Card className="p-5 lg:col-span-5">
              <h2 className="text-sm font-semibold text-slate-900">
                Resource Inspector ({bundleEntries.length})
              </h2>
              {envelope ? (
                <>
                  <div className="mt-3 flex flex-wrap gap-1.5">
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedResourceFilter("ALL");
                        setSelectedPreviewKey("BUNDLE");
                        setCustomJsonInput(JSON.stringify(envelope.fhir_payload, null, 2));
                      }}
                      className={`rounded-md border px-2.5 py-1 text-[11px] font-medium ${
                        selectedResourceFilter === "ALL"
                          ? "border-teal-700 bg-teal-50 text-teal-800"
                          : "border-slate-200 bg-white text-slate-700"
                      }`}
                    >
                      All ({bundleEntries.length})
                    </button>
                    {Object.entries(resourceCounts).map(([rt, count]) => (
                      <button
                        key={rt}
                        type="button"
                        onClick={() => setSelectedResourceFilter(rt)}
                        className={`rounded-md border px-2.5 py-1 text-[11px] font-medium ${
                          selectedResourceFilter === rt
                            ? "border-teal-700 bg-teal-50 text-teal-800"
                            : "border-slate-200 bg-white text-slate-700"
                        }`}
                      >
                        {rt} ({count})
                      </button>
                    ))}
                  </div>

                  <div className="mt-4 max-h-96 space-y-2 overflow-y-auto pr-1">
                    {filteredEntries.map((entry, index) => {
                      const res = entry.resource;
                      const key = `${res.resourceType}/${res.id ?? index}`;
                      const isSelected = selectedPreviewKey === key;
                      return (
                        <div
                          key={key}
                          className={`rounded-lg border p-3 text-xs ${
                            isSelected
                              ? "border-teal-600 bg-teal-50/60"
                              : "border-slate-200 bg-white"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold text-slate-900">
                              {res.resourceType}
                            </span>
                            <span className="font-mono text-[11px] text-slate-500">
                              {res.id ?? "no-id"}
                            </span>
                          </div>
                          <div className="mt-2 flex flex-wrap gap-2">
                            <button
                              type="button"
                              onClick={() => {
                                setSelectedPreviewKey(key);
                                setCustomJsonInput(JSON.stringify(res, null, 2));
                              }}
                              className="rounded border border-slate-300 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50"
                            >
                              Preview Entry JSON
                            </button>
                            {(res.resourceType === "Patient" ||
                              res.resourceType === "DiagnosticReport" ||
                              res.resourceType === "Observation" ||
                              res.resourceType === "DocumentReference" ||
                              res.resourceType === "Consent") && (
                              <button
                                type="button"
                                onClick={() => void handleFetchSingleResource(res)}
                                className="rounded border border-teal-200 bg-teal-50 px-2 py-1 text-[11px] font-medium text-teal-800 hover:bg-teal-100"
                              >
                                Export Standalone
                              </button>
                            )}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </>
              ) : (
                <p className="mt-3 text-xs text-slate-500">
                  Run a FHIR R4 Bundle export to inspect individual mapped resources and
                  terminology metadata.
                </p>
              )}
            </Card>

            <Card className="p-5 lg:col-span-7">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-slate-900">
                  FHIR R4 JSON Payload & Validator
                </h2>
                <button
                  type="button"
                  onClick={() => void handleValidateCustomJson()}
                  disabled={isValidating || !activeJsonPreview}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  {isValidating && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                  Validate JSON Payload
                </button>
              </div>
              <textarea
                aria-label="FHIR R4 JSON Payload"
                value={activeJsonPreview}
                onChange={(e) => setCustomJsonInput(e.target.value)}
                rows={16}
                placeholder='{"resourceType": "Observation", ...}'
                className="mt-3 w-full rounded-lg border border-slate-300 bg-slate-950 p-3 font-mono text-xs text-slate-100 focus:border-teal-500 focus:outline-none"
              />
            </Card>
          </div>

          <Card className="p-5">
            <h2 className="text-sm font-semibold text-slate-900">
              FHIR Interoperability Export History
            </h2>
            <p className="mt-1 text-xs text-slate-500">
              Metadata-only export ledger scoped to your authorized access context (raw PHI JSON
              is never persisted in export history).
            </p>
            {history.length === 0 ? (
              <p className="mt-4 text-xs text-slate-500">
                No FHIR exports recorded yet for this scope.
              </p>
            ) : (
              <div className="mt-4 overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2 font-medium">Identifier</th>
                      <th className="px-3 py-2 font-medium">Resource</th>
                      <th className="px-3 py-2 font-medium">Bundle Type</th>
                      <th className="px-3 py-2 font-medium">Counts</th>
                      <th className="px-3 py-2 font-medium">Validation</th>
                      <th className="px-3 py-2 font-medium">Exported At</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {history.map((item) => (
                      <tr key={item.id}>
                        <td className="px-3 py-2 font-mono text-[11px] text-slate-800">
                          {item.export_identifier}
                        </td>
                        <td className="px-3 py-2 text-slate-800">{item.resource_type}</td>
                        <td className="px-3 py-2 text-slate-600">
                          {item.bundle_type ?? "-"}
                        </td>
                        <td className="px-3 py-2 text-slate-700">
                          {item.resource_count} res / {item.observation_count} obs
                        </td>
                        <td className="px-3 py-2">
                          <Badge variant={getValidationBadgeVariant(item.validation_status)}>
                            {item.validation_status}
                          </Badge>
                        </td>
                        <td className="px-3 py-2 text-slate-600">
                          {new Date(item.exported_at).toLocaleString()}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </>
      )}
    </div>
  );
}

export default function FhirInteroperabilityPage() {
  return (
    <Suspense
      fallback={
        <div className="p-6 text-sm text-slate-500">
          Loading HL7 FHIR R4 interoperability workspace...
        </div>
      }
    >
      <FhirWorkspaceContent />
    </Suspense>
  );
}
