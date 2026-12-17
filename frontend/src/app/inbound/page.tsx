"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Eye,
  FileSearch,
  Loader2,
  RefreshCw,
  Send,
  ShieldAlert,
  ShieldCheck,
  UserCheck,
  XCircle,
} from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import {
  ApiRequestError,
  approveInboundItem,
  getInboundQuarantineItemDetail,
  listInboundJobs,
  listInboundQuarantineItems,
  listOrganizationIntegrations,
  matchInboundItemPatient,
  recoverInboundJobs,
  rejectInboundItem,
  requestInboundAdditionalReview,
  submitInboundFhirPayload,
} from "@/lib/api";
import type {
  ExternalIntegrationRecord,
  InboundDuplicateStatus,
  InboundIngestionStatus,
  InboundJobRecord,
  InboundQuarantineItemDetailRecord,
  InboundQuarantineItemRecord,
  PatientMatchStatus,
} from "@/types/labsense";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

const ALL_STATUSES: Array<{ value: "" | InboundIngestionStatus; label: string }> = [
  { value: "", label: "All statuses" },
  { value: "received", label: "Received" },
  { value: "validated", label: "Validated" },
  { value: "quarantined", label: "Quarantined" },
  { value: "awaiting_review", label: "Awaiting Review" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
  { value: "failed", label: "Failed" },
];

function statusBadgeVariant(
  status: InboundIngestionStatus,
): "normal" | "warning" | "alert" | "neutral" {
  switch (status) {
    case "approved":
      return "normal";
    case "awaiting_review":
    case "quarantined":
    case "validated":
      return "warning";
    case "rejected":
    case "failed":
      return "alert";
    case "received":
    default:
      return "neutral";
  }
}

function statusLabel(status: InboundIngestionStatus): string {
  switch (status) {
    case "received":
      return "Received";
    case "validated":
      return "Validated";
    case "quarantined":
      return "Quarantined";
    case "awaiting_review":
      return "Awaiting Review";
    case "approved":
      return "Approved";
    case "rejected":
      return "Rejected";
    case "failed":
      return "Failed";
  }
}

function matchBadgeVariant(
  matchStatus: PatientMatchStatus,
): "normal" | "warning" | "alert" | "neutral" {
  switch (matchStatus) {
    case "matched_verified_identifier":
    case "manual_linked":
      return "normal";
    case "ambiguous":
      return "alert";
    case "not_applicable":
      return "neutral";
    case "unmatched":
    default:
      return "warning";
  }
}

function matchLabel(matchStatus: PatientMatchStatus): string {
  switch (matchStatus) {
    case "matched_verified_identifier":
      return "Verified Identifier Match";
    case "manual_linked":
      return "Manually Linked";
    case "not_applicable":
      return "Organization / Practitioner";
    case "ambiguous":
      return "Ambiguous (Human Review Required)";
    case "unmatched":
      return "Unmatched Patient";
  }
}

function duplicateBadgeVariant(
  dupStatus: InboundDuplicateStatus,
): "normal" | "warning" | "alert" | "neutral" {
  switch (dupStatus) {
    case "conflicting_measurement":
      return "alert";
    case "exact_duplicate":
    case "updated_version":
    case "repeated_report":
      return "warning";
    case "unique":
    default:
      return "normal";
  }
}

function formatDateTime(value: string | null): string {
  if (!value) {
    return "—";
  }
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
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

function InboundQuarantineContent() {
  const { user, activeOrganization, isLoading: isAuthLoading } = useTenantContext();
  const activeOrgId = activeOrganization?.id ?? null;

  const [jobs, setJobs] = useState<InboundJobRecord[]>([]);
  const [items, setItems] = useState<InboundQuarantineItemRecord[]>([]);
  const [integrations, setIntegrations] = useState<ExternalIntegrationRecord[]>([]);
  const [statusFilter, setStatusFilter] = useState<"" | InboundIngestionStatus>("");
  const [selectedItemId, setSelectedItemId] = useState<string>("");
  const [selectedDetail, setSelectedDetail] = useState<InboundQuarantineItemDetailRecord | null>(
    null,
  );

  const [isLoading, setIsLoading] = useState(false);
  const [isLoadingDetail, setIsLoadingDetail] = useState(false);
  const [isMutating, setIsMutating] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  // Manual link & decision form state
  const [matchPatientId, setMatchPatientId] = useState<string>("");
  const [matchNotes, setMatchNotes] = useState<string>("");
  const [reviewNotes, setReviewNotes] = useState<string>("");
  const [rejectionReason, setRejectionReason] = useState<string>("");

  // Optional synthetic sandbox payload submission panel
  const [showSubmitPanel, setShowSubmitPanel] = useState(false);
  const [submitIntegrationId, setSubmitIntegrationId] = useState<string>("");
  const [submitPayloadText, setSubmitPayloadText] = useState<string>(() =>
    JSON.stringify(
      {
        resourceType: "Observation",
        id: "syn-obs-inbound-1",
        status: "final",
        code: {
          coding: [{ system: "http://loinc.org", code: "2345-7", display: "Glucose" }],
          text: "Glucose",
        },
        subject: { reference: "Patient/SYN-EXT-001" },
        effectiveDateTime: "2026-12-09T09:00:00Z",
        valueQuantity: { value: 98, unit: "mg/dL", system: "http://unitsofmeasure.org", code: "mg/dL" },
      },
      null,
      2,
    ),
  );

  const inboundIntegrations = useMemo(
    () => integrations.filter((item) => item.inbound_enabled),
    [integrations],
  );

  const canReviewClinically =
    activeOrganization?.membership_role === "doctor" ||
    activeOrganization?.membership_role === "laboratory_staff";
  const isViewerRole = activeOrganization?.membership_role === "viewer";

  const canPromoteResource =
    selectedDetail !== null &&
    ["Observation", "DiagnosticReport", "DocumentReference"].includes(selectedDetail.resource_type);

  const loadWorkspace = useCallback(
    async (signal?: AbortSignal) => {
      if (!activeOrgId) {
        return;
      }
      setIsLoading(true);
      setErrorMessage(null);
      try {
        const [jobResp, itemResp, intResp] = await Promise.all([
          listInboundJobs(activeOrgId, { limit: 25 }, signal),
          listInboundQuarantineItems(
            activeOrgId,
            {
              reviewStatus: statusFilter || undefined,
              limit: 50,
            },
            signal,
          ),
          listOrganizationIntegrations(activeOrgId, signal),
        ]);
        setJobs(jobResp.items);
        setItems(itemResp.items);
        setIntegrations(intResp.items);
        const enabledList = intResp.items.filter(
          (item: ExternalIntegrationRecord) => Boolean(item.inbound_enabled),
        );
        setSubmitIntegrationId((prev) =>
          enabledList.some((item: ExternalIntegrationRecord) => item.id === prev)
            ? prev
            : (enabledList[0]?.id ?? ""),
        );
        setSelectedItemId((prev) => {
          if (prev && itemResp.items.some((item: InboundQuarantineItemRecord) => item.id === prev)) {
            return prev;
          }
          return itemResp.items[0]?.id ?? "";
        });
      } catch (err) {
        if ((err as { name?: string })?.name === "AbortError") {
          return;
        }
        setJobs([]);
        setItems([]);
        setSelectedItemId("");
        setSelectedDetail(null);
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load inbound FHIR quarantine workspace.",
        );
      } finally {
        setIsLoading(false);
      }
    },
    [activeOrgId, statusFilter],
  );

  useEffect(() => {
    if (isAuthLoading) {
      return;
    }
    if (!user || !activeOrgId) {
      let active = true;
      Promise.resolve().then(() => {
        if (!active) return;
        setJobs([]);
        setItems([]);
        setSelectedItemId("");
        setSelectedDetail(null);
        setMatchPatientId("");
        setErrorMessage(null);
      });
      return () => {
        active = false;
      };
    }
    const controller = new AbortController();
    Promise.resolve().then(() => {
      if (!controller.signal.aborted) {
        void loadWorkspace(controller.signal);
      }
    });
    return () => controller.abort();
  }, [isAuthLoading, user, activeOrgId, loadWorkspace]);

  useEffect(() => {
    if (!activeOrgId || !selectedItemId) {
      return;
    }
    const controller = new AbortController();
    getInboundQuarantineItemDetail(activeOrgId, selectedItemId, controller.signal)
      .then((detail) => {
        setSelectedDetail(detail);
        setMatchPatientId(detail.matched_patient_id ?? "");
      })
      .catch((err) => {
        if ((err as { name?: string })?.name !== "AbortError") {
          setSelectedDetail(null);
        }
      })
      .finally(() => setIsLoadingDetail(false));
    return () => controller.abort();
  }, [activeOrgId, selectedItemId]);

  const handleSelectItem = (itemId: string) => {
    setSelectedItemId(itemId);
    setIsLoadingDetail(true);
  };

  const handleMatchPatient = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!activeOrgId || !selectedDetail || !matchPatientId) {
      return;
    }
    const cleanPatientId = matchPatientId.trim();
    if (!UUID_PATTERN.test(cleanPatientId)) {
      setErrorMessage("Enter a valid organization patient UUID before linking.");
      return;
    }
    setIsMutating("match");
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const updated = await matchInboundItemPatient(activeOrgId, selectedDetail.id, {
        patient_id: cleanPatientId,
        notes: matchNotes.trim() || undefined,
      });
      setStatusMessage(
        `Matched quarantined record to patient ${updated.matched_patient_id ?? cleanPatientId}. Active consent & clinical approval are still required before verification.`,
      );
      setMatchNotes("");
      await loadWorkspace();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to link patient.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleApprove = async () => {
    if (!activeOrgId || !selectedDetail) {
      return;
    }
    setIsMutating("approve");
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const updated = await approveInboundItem(activeOrgId, selectedDetail.id, {
        notes: reviewNotes.trim() || undefined,
      });
      setStatusMessage(
        updated.approved_test_result_id
          ? `Approved and promoted verified TestResult ${updated.approved_test_result_id}. Original values preserved cleanly.`
          : "Quarantined resource approved.",
      );
      setReviewNotes("");
      await loadWorkspace();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Clinical approval failed.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleReject = async () => {
    if (!activeOrgId || !selectedDetail) {
      return;
    }
    setIsMutating("reject");
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await rejectInboundItem(activeOrgId, selectedDetail.id, {
        rejection_reason: rejectionReason.trim() || "Clinician rejected quarantined FHIR record.",
        notes: reviewNotes.trim() || undefined,
      });
      setStatusMessage("Quarantined record rejected. No verified clinical records were modified.");
      setRejectionReason("");
      setReviewNotes("");
      await loadWorkspace();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to reject quarantined record.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleRequestReview = async () => {
    if (!activeOrgId || !selectedDetail) {
      return;
    }
    setIsMutating("review");
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      await requestInboundAdditionalReview(activeOrgId, selectedDetail.id, {
        notes: reviewNotes.trim() || "Flagged for secondary clinician verification.",
      });
      setStatusMessage("Quarantined item marked as awaiting additional clinical review.");
      setReviewNotes("");
      await loadWorkspace();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to flag for additional review.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleRecoverJobs = async () => {
    if (!activeOrgId) {
      return;
    }
    setIsMutating("recover");
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const result = await recoverInboundJobs(activeOrgId);
      setStatusMessage(
        `Recovered ${result.recovered_count} stalled inbound job(s); marked ${result.failed_exhausted_count} retry-exhausted job(s) failed.`,
      );
      await loadWorkspace();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Job recovery failed.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  const handleSubmitPayload = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!activeOrgId || !submitIntegrationId) {
      return;
    }
    setIsMutating("submit");
    setErrorMessage(null);
    setStatusMessage(null);
    try {
      const parsed = JSON.parse(submitPayloadText) as Record<string, unknown>;
      const job = await submitInboundFhirPayload(activeOrgId, submitIntegrationId, parsed);
      setStatusMessage(
        `Inbound submission ${job.ingestion_identifier} accepted into encrypted quarantine (${job.status}).`,
      );
      setShowSubmitPanel(false);
      await loadWorkspace();
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : err instanceof Error
            ? err.message
            : "Inbound FHIR payload submission failed.",
      );
    } finally {
      setIsMutating(null);
    }
  };

  if (isAuthLoading) {
    return (
      <div className="flex min-h-[240px] items-center justify-center text-sm text-slate-600">
        <Loader2 className="mr-2 h-4 w-4 animate-spin" />
        Loading security context...
      </div>
    );
  }

  if (!user) {
    return (
      <SectionCard title="Sign in required">
        <div className="space-y-3 text-sm text-slate-600">
          <p>
            Please sign in with an authorized clinician or organization account to inspect the
            inbound FHIR quarantine queue.
          </p>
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
            <ShieldAlert className="h-5 w-5 text-amber-600" />
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">
              Inbound FHIR Quarantine & Clinical Review
            </h1>
          </div>
          <p className="mt-1 text-sm text-slate-600">
            External HL7 FHIR R4 payloads remain strictly isolated in encrypted quarantine.
            Unapproved records never enter verified patient records, analytics, or PDF reports.
          </p>
        </div>
        {activeOrgId && (
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() => void handleRecoverJobs()}
              disabled={isMutating === "recover"}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              Recover Stalled Jobs
            </button>
            <button
              type="button"
              onClick={() => setShowSubmitPanel((v) => !v)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-clinical-600 px-3 py-2 text-xs font-semibold text-white hover:bg-clinical-700"
            >
              <Send className="h-3.5 w-3.5" />
              {showSubmitPanel ? "Close Test Submission" : "Submit Synthetic FHIR Payload"}
            </button>
          </div>
        )}
      </div>

      <SyntheticNotice />

      <div className="grid gap-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-xs text-amber-950 sm:grid-cols-2">
        <div className="flex items-start gap-2">
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <div>
            <p className="font-semibold">Quarantine Isolation Guarantee</p>
            <p className="mt-0.5">
              Quarantined resources are encrypted at rest and never overwrite existing clinician-verified
              measurements. Auto-merging on patient name, DOB, email, or phone is disabled.
            </p>
          </div>
        </div>
        <div className="flex items-start gap-2">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <div>
            <p className="font-semibold">Clinician & Consent Gate</p>
            <p className="mt-0.5">
              Promotion to verified <span className="font-mono">TestResult</span> requires an
              explicit <span className="font-semibold">Doctor</span> or{" "}
              <span className="font-semibold">Laboratory Staff</span> decision plus active
              non-expired patient consent.
            </p>
          </div>
        </div>
      </div>

      {!activeOrgId && (
        <SectionCard title="Select an organization">
          <p className="text-sm text-slate-600">
            Choose an organization in the top tenant switcher to inspect inbound FHIR submissions.
          </p>
        </SectionCard>
      )}

      {activeOrgId && isViewerRole && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950">
          <span className="font-semibold">Viewer access restriction:</span> Inspecting decrypted
          quarantine payloads and performing patient links or clinical approvals is disabled for your
          role.
        </div>
      )}

      {errorMessage && (
        <div className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{errorMessage}</span>
        </div>
      )}

      {statusMessage && (
        <div className="flex items-start gap-2 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{statusMessage}</span>
        </div>
      )}

      {activeOrgId && showSubmitPanel && (
        <SectionCard
          title="Submit Inbound FHIR R4 Payload into Quarantine"
          subtitle="Requires an integration with inbound_enabled=true. Stored encrypted and queued asynchronously."
        >
          {inboundIntegrations.length === 0 ? (
            <p className="text-sm text-slate-600">
              No integrations currently have inbound ingestion enabled. Enable inbound FHIR on an
              integration under{" "}
              <Link href="/integrations" className="font-semibold text-clinical-700 underline">
                Integrations
              </Link>
              .
            </p>
          ) : (
            <form onSubmit={handleSubmitPayload} className="space-y-3">
              <div>
                <label className="block text-xs font-semibold text-slate-700">
                  Source Integration
                </label>
                <select
                  value={submitIntegrationId}
                  onChange={(e) => setSubmitIntegrationId(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm sm:w-96"
                >
                  {inboundIntegrations.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name} ({item.fhir_base_url})
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-700">
                  FHIR R4 JSON Payload (Patient, Observation, DiagnosticReport, DocumentReference, Organization, Practitioner, or Bundle)
                </label>
                <textarea
                  rows={8}
                  value={submitPayloadText}
                  onChange={(e) => setSubmitPayloadText(e.target.value)}
                  className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 font-mono text-xs"
                />
              </div>
              <button
                type="submit"
                disabled={isMutating === "submit"}
                className="inline-flex items-center gap-1.5 rounded-lg bg-clinical-600 px-4 py-2 text-sm font-semibold text-white hover:bg-clinical-700 disabled:opacity-60"
              >
                {isMutating === "submit" ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Send className="h-4 w-4" />
                )}
                Submit to Encrypted Quarantine
              </button>
            </form>
          )}
        </SectionCard>
      )}

      {activeOrgId && (
        <div className="grid gap-6 lg:grid-cols-12">
          <div className="space-y-6 lg:col-span-5">
            <SectionCard
              title={`Quarantined Records (${items.length})`}
              subtitle="Filter by lifecycle status. None of these appear in verified lab series until approved."
            >
              <div className="mb-3 flex flex-wrap gap-1.5">
                {ALL_STATUSES.map((opt) => (
                  <button
                    key={opt.label}
                    type="button"
                    onClick={() => setStatusFilter(opt.value)}
                    className={`rounded-full px-2.5 py-1 text-xs font-medium transition ${
                      statusFilter === opt.value
                        ? "bg-slate-900 text-white"
                        : "border border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>

              {isLoading ? (
                <div className="flex items-center gap-2 py-4 text-sm text-slate-500">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  Loading quarantine records...
                </div>
              ) : items.length === 0 ? (
                <p className="text-sm text-slate-500">
                  No inbound FHIR quarantine items match this filter.
                </p>
              ) : (
                <div className="space-y-2.5">
                  {items.map((item) => {
                    const selected = item.id === selectedItemId;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => handleSelectItem(item.id)}
                        className={`w-full rounded-xl border p-3.5 text-left transition ${
                          selected
                            ? "border-clinical-500 bg-clinical-50/40 ring-1 ring-clinical-500"
                            : "border-slate-200 bg-white hover:border-slate-300"
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <p className="text-sm font-semibold text-slate-900">
                              {item.resource_type}: {item.raw_display_name ?? item.external_resource_id ?? item.id.slice(0, 8)}
                            </p>
                            <p className="mt-0.5 text-xs text-slate-500">
                              Source: {item.integration_name ?? item.integration_id.slice(0, 8)}
                            </p>
                          </div>
                          <Badge variant={statusBadgeVariant(item.review_status)}>
                            {statusLabel(item.review_status)}
                          </Badge>
                        </div>

                        {item.raw_value_numeric !== null || item.raw_value_text ? (
                          <p className="mt-2 font-mono text-xs text-slate-800">
                            Reported value: {item.raw_value_numeric ?? item.raw_value_text}{" "}
                            {item.raw_unit ?? ""}
                          </p>
                        ) : null}

                        <div className="mt-2 flex flex-wrap gap-1.5">
                          <Badge variant={matchBadgeVariant(item.patient_match_status)}>
                            {matchLabel(item.patient_match_status)}
                          </Badge>
                          {item.duplicate_status !== "unique" && (
                            <Badge variant={duplicateBadgeVariant(item.duplicate_status)}>
                              {item.duplicate_status.replaceAll("_", " ")}
                            </Badge>
                          )}
                          <Badge
                            variant={item.validation_status === "valid" ? "normal" : "alert"}
                          >
                            R4: {item.validation_status}
                          </Badge>
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}
            </SectionCard>

            <SectionCard
              title={`Ingestion Batches (${jobs.length})`}
              subtitle="Non-PHI ingestion job metadata & Celery processing state"
            >
              {jobs.length === 0 ? (
                <p className="text-sm text-slate-500">No inbound ingestion batches yet.</p>
              ) : (
                <div className="space-y-2 text-xs">
                  {jobs.map((job) => (
                    <div
                      key={job.id}
                      className="rounded-lg border border-slate-200 bg-slate-50 p-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono font-semibold text-slate-900">
                          {job.ingestion_identifier}
                        </span>
                        <Badge variant={statusBadgeVariant(job.status)}>
                          {statusLabel(job.status)}
                        </Badge>
                      </div>
                      <p className="mt-1 text-slate-600">
                        {job.root_resource_type} ({job.resource_count} item
                        {job.resource_count === 1 ? "" : "s"}) &middot; Auth:{" "}
                        <span className="font-mono">{job.submission_auth_mode}</span>
                      </p>
                      {job.last_error_category && (
                        <p className="mt-1 text-rose-700">
                          {job.last_error_category}: {job.last_error_message_safe}
                        </p>
                      )}
                      <p className="mt-0.5 text-slate-500">
                        Received: {formatDateTime(job.received_at)}
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </SectionCard>
          </div>

          <div className="space-y-6 lg:col-span-7">
            {isLoadingDetail ? (
              <SectionCard title="Loading quarantined record...">
                <div className="flex items-center gap-2 text-sm text-slate-500">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  Decrypting quarantined FHIR resource...
                </div>
              </SectionCard>
            ) : selectedDetail ? (
              <>
                <SectionCard
                  title={`${selectedDetail.resource_type} Review — ${selectedDetail.raw_display_name ?? selectedDetail.external_resource_id ?? selectedDetail.id.slice(0, 8)}`}
                  subtitle={`Source integration: ${selectedDetail.integration_name ?? selectedDetail.integration_id} · Received ${formatDateTime(selectedDetail.created_at)}`}
                >
                  <div className="grid gap-3 rounded-lg bg-slate-50 p-3 text-xs sm:grid-cols-3">
                    <div>
                      <span className="text-slate-500">Lifecycle Status</span>
                      <div className="mt-1">
                        <Badge variant={statusBadgeVariant(selectedDetail.review_status)}>
                          {statusLabel(selectedDetail.review_status)}
                        </Badge>
                      </div>
                    </div>
                    <div>
                      <span className="text-slate-500">Patient Match</span>
                      <div className="mt-1">
                        <Badge variant={matchBadgeVariant(selectedDetail.patient_match_status)}>
                          {matchLabel(selectedDetail.patient_match_status)}
                        </Badge>
                      </div>
                    </div>
                    <div>
                      <span className="text-slate-500">Duplicate / Conflict Check</span>
                      <div className="mt-1">
                        <Badge variant={duplicateBadgeVariant(selectedDetail.duplicate_status)}>
                          {selectedDetail.duplicate_status.replaceAll("_", " ")}
                        </Badge>
                      </div>
                    </div>
                  </div>

                  {selectedDetail.duplicate_status === "conflicting_measurement" &&
                    selectedDetail.conflict_summary_json && (
                      <div className="mt-4 rounded-xl border border-rose-200 bg-rose-50 p-3.5 text-xs text-rose-900">
                        <p className="font-semibold">
                          Conflict With Existing Verified Measurement (Preserved Intact)
                        </p>
                        <div className="mt-2 grid gap-3 sm:grid-cols-2">
                          <div className="rounded-lg bg-white p-2.5">
                            <p className="font-semibold text-slate-700">Existing Verified Result</p>
                            <p className="mt-1 font-mono text-slate-900">
                              {String(
                                selectedDetail.conflict_summary_json.existing_numeric_value ??
                                  selectedDetail.conflict_summary_json.existing_value_numeric ??
                                  selectedDetail.conflict_summary_json.existing_value_text ??
                                  "—",
                              )}{" "}
                              {String(selectedDetail.conflict_summary_json.existing_unit ?? "")}
                            </p>
                          </div>
                          <div className="rounded-lg bg-white p-2.5">
                            <p className="font-semibold text-slate-700">Incoming Quarantined Value</p>
                            <p className="mt-1 font-mono text-slate-900">
                              {selectedDetail.raw_value_numeric ??
                                selectedDetail.raw_value_text ??
                                "—"}{" "}
                              {selectedDetail.raw_unit ?? ""}
                            </p>
                          </div>
                        </div>
                      </div>
                    )}

                  <div className="mt-4 grid gap-3 text-xs sm:grid-cols-2">
                    <div className="rounded-lg border border-slate-200 p-3">
                      <p className="font-semibold text-slate-700">Clinical Data & Terminology</p>
                      <dl className="mt-2 space-y-1">
                        <div className="flex justify-between gap-2">
                          <dt className="text-slate-500">Code System / Code</dt>
                          <dd className="font-mono text-slate-900">
                            {selectedDetail.raw_code ?? "Unmapped"}{" "}
                            {selectedDetail.raw_code_system ? `(${selectedDetail.raw_code_system})` : ""}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-2">
                          <dt className="text-slate-500">Original Value</dt>
                          <dd className="font-mono font-semibold text-slate-900">
                            {selectedDetail.raw_value_numeric ??
                              selectedDetail.raw_value_text ??
                              "—"}{" "}
                            {selectedDetail.raw_unit ?? ""}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-2">
                          <dt className="text-slate-500">Mapping Status</dt>
                          <dd className="font-mono text-slate-900">
                            {selectedDetail.mapping_status}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-2">
                          <dt className="text-slate-500">Effective Date</dt>
                          <dd className="text-slate-900">
                            {formatDateTime(selectedDetail.effective_at)}
                          </dd>
                        </div>
                      </dl>
                    </div>

                    <div className="rounded-lg border border-slate-200 p-3">
                      <p className="font-semibold text-slate-700">Source Provenance</p>
                      <dl className="mt-2 space-y-1">
                        <div className="flex justify-between gap-2">
                          <dt className="text-slate-500">External Resource ID</dt>
                          <dd className="font-mono text-slate-900">
                            {selectedDetail.external_resource_id ?? "—"}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-2">
                          <dt className="text-slate-500">Version ID</dt>
                          <dd className="font-mono text-slate-900">
                            {selectedDetail.external_version_id ?? "—"}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-2">
                          <dt className="text-slate-500">Matched Patient</dt>
                          <dd className="font-mono text-slate-900">
                            {selectedDetail.matched_patient_id ?? "Unlinked"}
                          </dd>
                        </div>
                        <div className="flex justify-between gap-2">
                          <dt className="text-slate-500">Active Consent Verified</dt>
                          <dd className="font-semibold text-slate-900">
                            {selectedDetail.consent_verified ? "Yes" : "No"}
                          </dd>
                        </div>
                      </dl>
                    </div>
                  </div>

                  {selectedDetail.validation_issues_json &&
                    selectedDetail.validation_issues_json.length > 0 && (
                      <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 p-3 text-xs text-amber-950">
                        <p className="font-semibold">Validation Findings</p>
                        <ul className="mt-1 list-disc space-y-0.5 pl-4">
                          {selectedDetail.validation_issues_json.map((issue, idx) => (
                            <li key={idx}>
                              <span className="font-mono font-semibold">
                                [{String(issue.severity ?? "info")}] {String(issue.code ?? "")}:
                              </span>{" "}
                              {String(issue.message ?? issue.details ?? issue.location ?? "")}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                </SectionCard>

                {selectedDetail.review_status !== "approved" &&
                  selectedDetail.review_status !== "rejected" && (
                    <SectionCard
                      title="Manual Patient Matching & Clinician Decision"
                      subtitle="Ambiguous or unmatched records require explicit patient linking and active patient consent prior to approval."
                    >
                      <form
                        onSubmit={handleMatchPatient}
                        className="mb-5 grid gap-2 rounded-lg border border-slate-200 bg-slate-50 p-3 sm:grid-cols-3"
                      >
                        <div className="sm:col-span-3">
                          <label className="block text-xs font-semibold text-slate-700">
                            Link Verified Organization Patient UUID
                          </label>
                        </div>
                        <input
                          aria-label="Organization Patient UUID"
                          value={matchPatientId}
                          onChange={(e) => setMatchPatientId(e.target.value)}
                          placeholder="00000000-0000-0000-0000-000000000000"
                          className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs"
                        />
                        <input
                          value={matchNotes}
                          onChange={(e) => setMatchNotes(e.target.value)}
                          placeholder="Verification basis note (optional)"
                          className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                        />
                        <button
                          type="submit"
                          disabled={!matchPatientId || isMutating === "match"}
                          className="inline-flex items-center justify-center gap-1 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-900 disabled:opacity-50"
                        >
                          <UserCheck className="h-3.5 w-3.5" />
                          Link Patient
                        </button>
                      </form>

                      <div className="space-y-3">
                        <div className="grid gap-3 sm:grid-cols-2">
                          <div>
                            <label className="block text-xs font-semibold text-slate-700">
                              Clinical Review Notes
                            </label>
                            <input
                              value={reviewNotes}
                              onChange={(e) => setReviewNotes(e.target.value)}
                              placeholder="Optional clinician review note"
                              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                            />
                          </div>
                          <div>
                            <label className="block text-xs font-semibold text-slate-700">
                              Rejection Reason (if rejecting)
                            </label>
                            <input
                              value={rejectionReason}
                              onChange={(e) => setRejectionReason(e.target.value)}
                              placeholder="Reason for quarantine rejection"
                              className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-xs"
                            />
                          </div>
                        </div>

                        {!canReviewClinically && (
                          <p className="text-xs text-amber-800">
                            Read-only role: clinical approval and rejection require an active{" "}
                            <span className="font-semibold">Doctor</span> or{" "}
                            <span className="font-semibold">Laboratory Staff</span> membership.
                          </p>
                        )}

                        <div className="flex flex-wrap gap-2">
                          <button
                            type="button"
                            onClick={() => void handleApprove()}
                            disabled={!canReviewClinically || !canPromoteResource || isMutating !== null}
                            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                          >
                            <CheckCircle2 className="h-3.5 w-3.5" />
                            Approve & Promote to Verified
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleRequestReview()}
                            disabled={!canReviewClinically || isMutating !== null}
                            className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2 text-xs font-semibold text-amber-900 hover:bg-amber-100 disabled:opacity-50"
                          >
                            <FileSearch className="h-3.5 w-3.5" />
                            Request Additional Review
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleReject()}
                            disabled={!canReviewClinically || isMutating !== null}
                            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-300 bg-rose-50 px-3.5 py-2 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                          >
                            <XCircle className="h-3.5 w-3.5" />
                            Reject Record
                          </button>
                        </div>
                      </div>
                    </SectionCard>
                  )}

                <SectionCard
                  title="Decrypted Quarantined FHIR JSON Preview"
                  subtitle="Stored encrypted at rest via AES-256-GCM; rendered strictly as escaped plain text."
                >
                  {selectedDetail.decrypted_resource_json ? (
                    <pre className="max-h-72 overflow-auto rounded-lg bg-slate-900 p-3 font-mono text-[11px] text-slate-100">
                      {JSON.stringify(selectedDetail.decrypted_resource_json, null, 2)}
                    </pre>
                  ) : (
                    <p className="text-xs text-slate-500">
                      Quarantined raw payload has been purged per retention policy or is unavailable.
                    </p>
                  )}
                </SectionCard>
              </>
            ) : (
              <SectionCard title="Select a quarantined record">
                <div className="flex items-center gap-2 text-sm text-slate-600">
                  <Eye className="h-4 w-4 text-slate-400" />
                  <span>
                    Choose an inbound record on the left to inspect validation findings, patient
                    matching, duplicate/conflict checks, and clinical review actions.
                  </span>
                </div>
              </SectionCard>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export default function InboundQuarantinePage() {
  return (
    <Suspense
      fallback={
        <div className="flex min-h-[240px] items-center justify-center text-sm text-slate-600">
          <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          Loading inbound quarantine workspace...
        </div>
      }
    >
      <InboundQuarantineContent />
    </Suspense>
  );
}
