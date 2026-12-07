"use client";

import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import {
  ApiRequestError,
  approveExtractedCandidate,
  editExtractedCandidate,
  fetchDocumentProcessingStatus,
  fetchExtractedResults,
  rejectExtractedCandidate,
  reviewCandidateMapping,
  searchCanonicalTests,
  startDocumentOcrProcessing,
} from "@/lib/api";
import type {
  CandidateReviewStatus,
  CanonicalTestSummary,
  ConfirmedTestResultSummary,
  DocumentProcessingJob,
  ExtractedLabCandidate,
  MedicalDocumentRecord,
} from "@/types/labsense";

interface OcrReviewPanelProps {
  document: MedicalDocumentRecord;
  organizationId?: string | null;
  canReview: boolean;
  canTriggerOcr?: boolean;
}

const STAGE_STEPS: { key: string; label: string }[] = [
  { key: "queued", label: "Queued" },
  { key: "verifying_integrity", label: "Verify Integrity" },
  { key: "running_ocr", label: "OCR / Text Extract" },
  { key: "parsing_candidates", label: "Parse Candidates" },
  { key: "completed", label: "Ready for Review" },
];

function formatConfidence(raw: string | number): string {
  const num = Number(raw);
  if (!Number.isFinite(num)) {
    return "—";
  }
  return `${Math.round(num * 100)}%`;
}

function getReviewBadge(status: CandidateReviewStatus) {
  switch (status) {
    case "approved":
      return { label: "Confirmed Result", variant: "normal" as const };
    case "edited":
      return { label: "Human-Reviewed Draft", variant: "info" as const };
    case "rejected":
      return { label: "Rejected", variant: "alert" as const };
    default:
      return { label: "Extracted Candidate", variant: "warning" as const };
  }
}

export function OcrReviewPanel({
  document,
  organizationId,
  canReview,
  canTriggerOcr = canReview,
}: OcrReviewPanelProps) {
  const [job, setJob] = useState<DocumentProcessingJob | null>(null);
  const [candidates, setCandidates] = useState<ExtractedLabCandidate[]>([]);
  const [confirmedResults, setConfirmedResults] = useState<ConfirmedTestResultSummary[]>([]);
  const [statusFilter, setStatusFilter] = useState<CandidateReviewStatus | "">("");

  const [isLoading, setIsLoading] = useState(true);
  const [isStartingJob, setIsStartingJob] = useState(false);
  const [showRawText, setShowRawText] = useState(false);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editTestName, setEditTestName] = useState("");
  const [editResultValue, setEditResultValue] = useState("");
  const [editUnit, setEditUnit] = useState("");
  const [editRefRange, setEditRefRange] = useState("");
  const [editPrintedFlag, setEditPrintedFlag] = useState("");

  const [confirmApproveId, setConfirmApproveId] = useState<string | null>(null);
  const [rejectingId, setRejectingId] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState("");
  const [busyCandidateId, setBusyCandidateId] = useState<string | null>(null);

  const [catalogueTests, setCatalogueTests] = useState<CanonicalTestSummary[]>([]);
  const [selectedParamByCandidate, setSelectedParamByCandidate] = useState<Record<string, string>>(
    {},
  );
  const [convertUnitByCandidate, setConvertUnitByCandidate] = useState<Record<string, boolean>>({});

  const [feedbackMessage, setFeedbackMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!canReview) {
      return;
    }
    const controller = new AbortController();
    searchCanonicalTests({ limit: 200 }, controller.signal)
      .then((res) => setCatalogueTests(res.items ?? []))
      .catch(() => {
        // Non-fatal in offline/mocked review tests; suggested mapping still renders.
      });
    return () => controller.abort();
  }, [canReview]);

  // Load initial extraction results & job status whenever document or filter changes.
  useEffect(() => {
    const controller = new AbortController();
    async function loadExtracted() {
      setIsLoading(true);
      setErrorMessage(null);
      try {
        const res = await fetchExtractedResults(
          document.id,
          { reviewStatus: statusFilter, organizationId },
          controller.signal,
        );
        setJob(res.processing_job);
        setCandidates(res.items);
        setConfirmedResults(res.confirmed_results);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load OCR extraction results for this document.",
        );
      } finally {
        setIsLoading(false);
      }
    }
    void loadExtracted();
    return () => controller.abort();
  }, [document.id, organizationId, statusFilter]);

  // Bounded polling while an OCR background job is queued or running.
  useEffect(() => {
    if (!job || (job.status !== "queued" && job.status !== "running")) {
      return;
    }
    const timer = window.setInterval(() => {
      void (async () => {
        try {
          const updatedJob = await fetchDocumentProcessingStatus(document.id, organizationId);
          setJob(updatedJob);
          if (updatedJob.status === "completed" || updatedJob.status === "failed") {
            const refreshed = await fetchExtractedResults(document.id, {
              reviewStatus: statusFilter,
              organizationId,
            });
            setJob(refreshed.processing_job);
            setCandidates(refreshed.items);
            setConfirmedResults(refreshed.confirmed_results);
          }
        } catch {
          // Transient polling error handled gracefully without overwriting view.
        }
      })();
    }, 1500);

    return () => window.clearInterval(timer);
  }, [job, document.id, organizationId, statusFilter]);

  const handleStartProcessing = async (forceReprocess = false) => {
    if (isStartingJob) {
      return;
    }
    setIsStartingJob(true);
    setErrorMessage(null);
    setFeedbackMessage(null);
    try {
      const queued = await startDocumentOcrProcessing(document.id, {
        forceReprocess,
        organizationId,
      });
      setJob(queued);
      setFeedbackMessage(
        "OCR extraction queued in background. Candidates will appear here for human review once ready.",
      );
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to start OCR processing.",
      );
    } finally {
      setIsStartingJob(false);
    }
  };

  const beginEdit = (candidate: ExtractedLabCandidate) => {
    setEditingId(candidate.id);
    setConfirmApproveId(null);
    setRejectingId(null);
    setEditTestName(candidate.test_name_original);
    setEditResultValue(candidate.result_value_original);
    setEditUnit(candidate.unit_original ?? "");
    setEditRefRange(candidate.reference_range_original ?? "");
    setEditPrintedFlag(candidate.printed_flag ?? "");
    setErrorMessage(null);
  };

  const handleSaveEdit = async (candidateId: string) => {
    if (busyCandidateId === candidateId) {
      return;
    }
    setBusyCandidateId(candidateId);
    setErrorMessage(null);
    setFeedbackMessage(null);
    try {
      const updated = await editExtractedCandidate(
        candidateId,
        {
          test_name_original: editTestName.trim(),
          result_value_original: editResultValue.trim(),
          unit_original: editUnit.trim() || null,
          reference_range_original: editRefRange.trim() || null,
          printed_flag: editPrintedFlag.trim() || null,
        },
        organizationId,
      );
      setCandidates((prev) => prev.map((c) => (c.id === candidateId ? updated : c)));
      setEditingId(null);
      setFeedbackMessage(
        `Saved draft edits for "${updated.test_name_original}". Explicit approval is still required to confirm.`,
      );
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Unable to update candidate values.",
      );
    } finally {
      setBusyCandidateId(null);
    }
  };

  const handleConfirmApprove = async (candidateId: string) => {
    if (busyCandidateId === candidateId) {
      return;
    }
    setBusyCandidateId(candidateId);
    setErrorMessage(null);
    setFeedbackMessage(null);
    try {
      const result = await approveExtractedCandidate(candidateId, organizationId);
      setCandidates((prev) => prev.map((c) => (c.id === candidateId ? result.candidate : c)));
      setConfirmedResults((prev) => [
        ...prev.filter((r) => r.id !== result.confirmed_result.id),
        result.confirmed_result,
      ]);
      setConfirmApproveId(null);
      setEditingId(null);
      setFeedbackMessage(
        `Confirmed "${result.confirmed_result.raw_parameter_name}" into verified laboratory results.`,
      );
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Failed to approve candidate result.",
      );
    } finally {
      setBusyCandidateId(null);
    }
  };

  const handleConfirmReject = async (candidateId: string) => {
    if (busyCandidateId === candidateId) {
      return;
    }
    setBusyCandidateId(candidateId);
    setErrorMessage(null);
    setFeedbackMessage(null);
    try {
      const rejected = await rejectExtractedCandidate(
        candidateId,
        rejectReason.trim() || undefined,
        organizationId,
      );
      setCandidates((prev) => prev.map((c) => (c.id === candidateId ? rejected : c)));
      setRejectingId(null);
      setRejectReason("");
      setConfirmApproveId(null);
      setFeedbackMessage(`Rejected candidate "${rejected.test_name_original}".`);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Unable to reject candidate.",
      );
    } finally {
      setBusyCandidateId(null);
    }
  };

  const handleMappingDecision = async (
    candidate: ExtractedLabCandidate,
    action: "confirm" | "reject",
  ) => {
    if (busyCandidateId === candidate.id) {
      return;
    }
    setBusyCandidateId(candidate.id);
    setErrorMessage(null);
    setFeedbackMessage(null);
    try {
      const targetParamId =
        action === "confirm"
          ? selectedParamByCandidate[candidate.id] ||
            candidate.mapped_parameter_id ||
            candidate.suggested_parameter_id ||
            null
          : null;
      const updated = await reviewCandidateMapping(
        candidate.id,
        {
          action,
          parameter_id: targetParamId,
          convert_to_standard_unit:
            action === "confirm" ? Boolean(convertUnitByCandidate[candidate.id]) : false,
        },
        organizationId,
      );
      setCandidates((prev) => prev.map((c) => (c.id === candidate.id ? updated : c)));
      setFeedbackMessage(
        action === "confirm"
          ? `Confirmed canonical test mapping "${updated.mapped_parameter_name}" for "${updated.test_name_original}".`
          : `Rejected suggested mapping for "${updated.test_name_original}" (original name preserved).`,
      );
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError ? err.message : "Unable to update canonical mapping.",
      );
    } finally {
      setBusyCandidateId(null);
    }
  };

  const isJobActive = job?.status === "queued" || job?.status === "running";
  const stageIndex = job ? STAGE_STEPS.findIndex((s) => s.key === job.processing_stage) : -1;

  return (
    <Card className="p-5">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-slate-900">
            OCR Laboratory Extraction & Human Review
          </h3>
          <p className="mt-0.5 text-xs text-slate-500">
            Local PyMuPDF + Tesseract extraction only. No external APIs, no automatic medical
            confirmation, and no diagnostic recommendations.
          </p>
        </div>

        {canTriggerOcr ? (
          <div className="flex flex-wrap items-center gap-2">
            {!job || job.status === "failed" ? (
              <button
                type="button"
                disabled={isStartingJob || isJobActive || document.document_status !== "active"}
                onClick={() => void handleStartProcessing(false)}
                className="rounded-md bg-teal-700 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-teal-800 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isStartingJob
                  ? "Starting OCR..."
                  : job?.status === "failed"
                    ? "Retry OCR Extraction"
                    : "Run OCR Extraction"}
              </button>
            ) : (
              <button
                type="button"
                disabled={isStartingJob || isJobActive || document.document_status !== "active"}
                onClick={() => void handleStartProcessing(true)}
                className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {isJobActive ? "Processing..." : "Reprocess Document"}
              </button>
            )}
          </div>
        ) : null}
      </div>

      <div className="mb-4 rounded-md border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs text-amber-900">
        <strong>Human Verification Required:</strong> OCR candidates remain unconfirmed drafts until
        reviewed and explicitly approved by a doctor or laboratory staff member. Confidence scores
        show OCR engine clarity and heuristic rule-match completeness only—never medically validated
        probabilities.
      </div>

      {canTriggerOcr && !canReview ? (
        <div className="mb-4 rounded-md border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-700">
          Organization administrators may trigger OCR extraction, while editing, approving, or
          rejecting clinical laboratory values requires a <code>doctor</code> or{" "}
          <code>laboratory_staff</code> membership.
        </div>
      ) : null}

      {feedbackMessage ? (
        <div
          role="status"
          className="mb-4 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800"
        >
          {feedbackMessage}
        </div>
      ) : null}

      {errorMessage ? (
        <div
          role="alert"
          className="mb-4 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
        >
          {errorMessage}
        </div>
      ) : null}

      {isLoading ? (
        <p className="py-4 text-xs text-slate-500">Loading OCR processing status...</p>
      ) : !job ? (
        <div className="rounded-md border border-dashed border-slate-300 bg-slate-50 p-4 text-xs text-slate-600">
          OCR extraction has not been run for this document yet.
          {canReview
            ? " Click Run OCR Extraction to inspect embedded text or run local Tesseract OCR."
            : ""}
        </div>
      ) : (
        <div className="space-y-4">
          {/* Job Progress & Stage Pipeline */}
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-slate-700">Job Status:</span>
                <Badge
                  variant={
                    job.status === "completed"
                      ? "normal"
                      : job.status === "failed"
                        ? "alert"
                        : "info"
                  }
                >
                  {job.status}
                </Badge>
                {job.extraction_method ? (
                  <span className="text-slate-500">Method: {job.extraction_method}</span>
                ) : null}
                {job.page_count ? (
                  <span className="text-slate-500">· Pages: {job.page_count}</span>
                ) : null}
                {job.retry_count > 0 ? (
                  <span className="text-slate-500">· Retries: {job.retry_count}</span>
                ) : null}
              </div>

              {job.extracted_text ? (
                <button
                  type="button"
                  aria-expanded={showRawText}
                  onClick={() => setShowRawText((prev) => !prev)}
                  className="font-medium text-teal-800 underline underline-offset-2"
                >
                  {showRawText ? "Hide Extracted OCR Text" : "View Extracted OCR Text"}
                </button>
              ) : null}
            </div>

            {job.status !== "failed" ? (
              <div className="mt-3 grid grid-cols-5 gap-1.5">
                {STAGE_STEPS.map((step, idx) => {
                  const isDone = job.status === "completed" || (stageIndex >= 0 && idx < stageIndex);
                  const isCurrent = job.status !== "completed" && idx === stageIndex;
                  return (
                    <div
                      key={step.key}
                      className={`rounded px-2 py-1 text-center text-[11px] font-medium ${
                        isDone
                          ? "bg-teal-100 text-teal-900"
                          : isCurrent
                            ? "bg-blue-100 text-blue-900"
                            : "bg-white text-slate-400"
                      }`}
                    >
                      {step.label}
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="mt-2 rounded border border-rose-200 bg-white px-3 py-2 text-xs text-rose-800">
                Processing failed ({job.error_code ?? "ocr_error"}):{" "}
                {job.error_message_safe ?? "OCR extraction could not complete."}
              </div>
            )}

            {showRawText && job.extracted_pages.length > 0 ? (
              <div className="mt-3 space-y-2 border-t border-slate-200 pt-3">
                {job.extracted_pages.map((page) => (
                  <div
                    key={page.page_number}
                    className="rounded border border-slate-200 bg-white p-2.5"
                  >
                    <div className="mb-1 text-[11px] font-semibold text-slate-600">
                      Page {page.page_number} ({page.method})
                    </div>
                    <pre className="max-h-48 overflow-auto whitespace-pre-wrap font-mono text-[11px] text-slate-800">
                      {page.text || "(No extractable text on this page)"}
                    </pre>
                  </div>
                ))}
              </div>
            ) : null}
          </div>

          {/* Unconfirmed & Reviewed Candidates Table */}
          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h4 className="text-xs font-semibold uppercase tracking-wide text-slate-700">
                Extracted Laboratory Candidates ({candidates.length})
              </h4>
              <select
                aria-label="Filter candidates by review status"
                value={statusFilter}
                onChange={(event) =>
                  setStatusFilter(event.target.value as CandidateReviewStatus | "")
                }
                className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-700"
              >
                <option value="">All Candidates</option>
                <option value="pending">Pending Review</option>
                <option value="edited">Human-Reviewed Draft</option>
                <option value="approved">Confirmed Result</option>
                <option value="rejected">Rejected</option>
              </select>
            </div>

            {candidates.length === 0 ? (
              <p className="rounded border border-slate-200 bg-slate-50 px-3 py-4 text-center text-xs text-slate-500">
                No extracted laboratory candidates match the current filter.
              </p>
            ) : (
              <div className="overflow-x-auto rounded-lg border border-slate-200">
                <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2 font-medium">Test & Source</th>
                      <th className="px-3 py-2 font-medium">Result</th>
                      <th className="px-3 py-2 font-medium">Unit</th>
                      <th className="px-3 py-2 font-medium">Reference Range</th>
                      <th className="px-3 py-2 font-medium">Confidence</th>
                      <th className="px-3 py-2 font-medium">Review State</th>
                      {canReview ? (
                        <th className="px-3 py-2 font-medium text-right">Actions</th>
                      ) : null}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100 bg-white">
                    {candidates.map((candidate) => {
                      const badge = getReviewBadge(candidate.review_status);
                      const isEditing = editingId === candidate.id;
                      const isBusy = busyCandidateId === candidate.id;
                      const isFinal =
                        candidate.review_status === "approved" ||
                        candidate.review_status === "rejected";

                      return (
                        <tr key={candidate.id} className="align-top hover:bg-slate-50/70">
                          <td className="px-3 py-2.5">
                            {isEditing ? (
                              <input
                                aria-label="Edit test name"
                                type="text"
                                value={editTestName}
                                onChange={(e) => setEditTestName(e.target.value)}
                                className="w-full rounded border border-slate-300 px-2 py-1 text-xs"
                              />
                            ) : (
                              <>
                                <div className="font-medium text-slate-900">
                                  {candidate.test_name_original}
                                </div>
                                {candidate.mapping_status === "confirmed" &&
                                candidate.mapped_parameter_name ? (
                                  <div className="mt-1 flex flex-wrap items-center gap-1 text-[11px] text-teal-800">
                                    <Badge variant="normal">
                                      Mapped: {candidate.mapped_parameter_name} (
                                      {candidate.mapped_parameter_code})
                                    </Badge>
                                    {candidate.convert_to_standard_unit &&
                                    candidate.mapped_standard_unit ? (
                                      <span className="text-[10px] text-teal-700">
                                        Convert on approve → {candidate.mapped_standard_unit}
                                      </span>
                                    ) : null}
                                  </div>
                                ) : candidate.mapping_status === "rejected" ? (
                                  <div className="mt-1 text-[11px] text-slate-500">
                                    Canonical mapping rejected (original label preserved)
                                  </div>
                                ) : candidate.suggested_parameter_name ? (
                                  <div className="mt-1 space-y-0.5">
                                    <div className="flex flex-wrap items-center gap-1 text-[11px]">
                                      <Badge
                                        variant={
                                          candidate.mapping_status === "needs_manual_review"
                                            ? "warning"
                                            : "info"
                                        }
                                      >
                                        Suggested: {candidate.suggested_parameter_name}
                                        {candidate.suggested_parameter_code
                                          ? ` (${candidate.suggested_parameter_code})`
                                          : ""}
                                      </Badge>
                                      {candidate.mapping_confidence !== null &&
                                      candidate.mapping_confidence !== undefined ? (
                                        <span className="text-[10px] text-slate-500">
                                          {formatConfidence(candidate.mapping_confidence)} match
                                        </span>
                                      ) : null}
                                    </div>
                                    {candidate.mapping_rationale ? (
                                      <div className="text-[10px] text-slate-500">
                                        {candidate.mapping_rationale}
                                      </div>
                                    ) : null}
                                  </div>
                                ) : candidate.mapping_rationale ? (
                                  <div className="mt-1 text-[11px] text-amber-800">
                                    {candidate.mapping_status === "needs_manual_review"
                                      ? `Manual Review: ${candidate.mapping_rationale}`
                                      : candidate.mapping_rationale}
                                  </div>
                                ) : candidate.normalized_test_name ? (
                                  <div className="text-[11px] text-slate-500">
                                    Normalized: {candidate.normalized_test_name}
                                  </div>
                                ) : null}
                                {canReview && !isFinal ? (
                                  <div className="mt-1.5 flex flex-wrap items-center gap-1.5 rounded border border-slate-200 bg-slate-50 p-1.5">
                                    <select
                                      aria-label={`Select canonical mapping for ${candidate.test_name_original}`}
                                      value={
                                        selectedParamByCandidate[candidate.id] ??
                                        candidate.mapped_parameter_id ??
                                        candidate.suggested_parameter_id ??
                                        ""
                                      }
                                      onChange={(e) =>
                                        setSelectedParamByCandidate((prev) => ({
                                          ...prev,
                                          [candidate.id]: e.target.value,
                                        }))
                                      }
                                      className="max-w-[11rem] rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[11px]"
                                    >
                                      <option value="">-- Choose canonical test --</option>
                                      {candidate.suggested_parameter_id &&
                                      !catalogueTests.some(
                                        (t) => t.id === candidate.suggested_parameter_id,
                                      ) ? (
                                        <option value={candidate.suggested_parameter_id}>
                                          {candidate.suggested_parameter_name} (
                                          {candidate.suggested_parameter_code})
                                        </option>
                                      ) : null}
                                      {catalogueTests.map((t) => (
                                        <option key={t.id} value={t.id}>
                                          {t.name} ({t.code} · {t.standard_unit})
                                        </option>
                                      ))}
                                    </select>
                                    {candidate.is_numeric &&
                                    candidate.unit_compatibility?.conversion_available ? (
                                      <label className="inline-flex items-center gap-1 text-[10px] text-slate-700">
                                        <input
                                          type="checkbox"
                                          checked={Boolean(
                                            convertUnitByCandidate[candidate.id] ??
                                              candidate.convert_to_standard_unit,
                                          )}
                                          onChange={(e) =>
                                            setConvertUnitByCandidate((prev) => ({
                                              ...prev,
                                              [candidate.id]: e.target.checked,
                                            }))
                                          }
                                        />
                                        Convert to {candidate.unit_compatibility.standard_unit}
                                      </label>
                                    ) : null}
                                    <button
                                      type="button"
                                      disabled={isBusy}
                                      onClick={() =>
                                        void handleMappingDecision(candidate, "confirm")
                                      }
                                      className="rounded border border-teal-300 bg-teal-50 px-1.5 py-0.5 text-[10px] font-medium text-teal-800 hover:bg-teal-100 disabled:opacity-50"
                                    >
                                      Confirm Map
                                    </button>
                                    <button
                                      type="button"
                                      disabled={isBusy}
                                      onClick={() =>
                                        void handleMappingDecision(candidate, "reject")
                                      }
                                      className="rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[10px] text-slate-600 hover:bg-slate-100 disabled:opacity-50"
                                    >
                                      Reject Map
                                    </button>
                                  </div>
                                ) : null}
                              </>
                            )}
                            <div className="mt-1 font-mono text-[11px] text-slate-500">
                              Page {candidate.page_number}
                              {candidate.specimen ? ` · ${candidate.specimen}` : ""}
                              {candidate.collection_date ? ` · ${candidate.collection_date}` : ""}
                            </div>
                            <div className="mt-0.5 max-w-xs truncate font-mono text-[11px] text-slate-400">
                              Source: {candidate.source_text}
                            </div>
                          </td>

                          <td className="px-3 py-2.5">
                            {isEditing ? (
                              <input
                                aria-label="Edit result value"
                                type="text"
                                value={editResultValue}
                                onChange={(e) => setEditResultValue(e.target.value)}
                                className="w-24 rounded border border-slate-300 px-2 py-1 text-xs"
                              />
                            ) : (
                              <div className="flex items-center gap-1.5">
                                <span className="font-semibold text-slate-900">
                                  {candidate.result_value_original}
                                </span>
                                {candidate.printed_flag ? (
                                  <Badge variant="warning">{candidate.printed_flag}</Badge>
                                ) : null}
                              </div>
                            )}
                          </td>

                          <td className="px-3 py-2.5 text-slate-700">
                            {isEditing ? (
                              <input
                                aria-label="Edit unit"
                                type="text"
                                value={editUnit}
                                onChange={(e) => setEditUnit(e.target.value)}
                                className="w-20 rounded border border-slate-300 px-2 py-1 text-xs"
                              />
                            ) : (
                              candidate.unit_original || "—"
                            )}
                          </td>

                          <td className="px-3 py-2.5 text-slate-700">
                            {isEditing ? (
                              <div className="space-y-1">
                                <input
                                  aria-label="Edit reference range"
                                  type="text"
                                  value={editRefRange}
                                  onChange={(e) => setEditRefRange(e.target.value)}
                                  className="w-28 rounded border border-slate-300 px-2 py-1 text-xs"
                                />
                                <input
                                  aria-label="Edit printed flag"
                                  type="text"
                                  value={editPrintedFlag}
                                  onChange={(e) => setEditPrintedFlag(e.target.value)}
                                  placeholder="Printed flag"
                                  className="w-28 rounded border border-slate-300 px-2 py-1 text-xs"
                                />
                              </div>
                            ) : (
                              candidate.reference_range_original || "—"
                            )}
                          </td>

                          <td className="px-3 py-2.5">
                            <div className="flex flex-col gap-1 text-[11px]">
                              <span className="text-slate-700">
                                OCR:{" "}
                                <strong>
                                  {candidate.ocr_confidence !== null &&
                                  candidate.ocr_confidence !== undefined
                                    ? formatConfidence(candidate.ocr_confidence)
                                    : "Embedded PDF"}
                                </strong>
                              </span>
                              <span className="text-slate-600">
                                Parser (Heuristic):{" "}
                                <strong>{formatConfidence(candidate.parser_confidence)}</strong>
                              </span>
                              {candidate.needs_review ? (
                                <Badge variant="warning">Needs Review</Badge>
                              ) : null}
                              {candidate.review_notes ? (
                                <span className="text-[10px] text-slate-500">
                                  Flags: {candidate.review_notes}
                                </span>
                              ) : null}
                            </div>
                          </td>

                          <td className="px-3 py-2.5">
                            <div className="flex flex-col gap-1">
                              <Badge variant={badge.variant}>{badge.label}</Badge>
                              {candidate.rejection_reason ? (
                                <span className="text-[11px] text-rose-700">
                                  Reason: {candidate.rejection_reason}
                                </span>
                              ) : null}
                              {candidate.reviewed_at ? (
                                <span className="text-[11px] text-slate-400">
                                  Reviewed {candidate.reviewed_at.slice(0, 10)}
                                </span>
                              ) : null}
                            </div>
                          </td>

                          {canReview ? (
                            <td className="px-3 py-2.5 text-right">
                              {isEditing ? (
                                <div className="inline-flex gap-1.5">
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => void handleSaveEdit(candidate.id)}
                                    className="rounded bg-teal-700 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-teal-800 disabled:opacity-50"
                                  >
                                    {isBusy ? "Saving..." : "Save Edits"}
                                  </button>
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => setEditingId(null)}
                                    className="rounded border border-slate-300 px-2 py-1 text-[11px] text-slate-700"
                                  >
                                    Cancel
                                  </button>
                                </div>
                              ) : confirmApproveId === candidate.id ? (
                                <div className="inline-flex flex-col items-end gap-1">
                                  <span className="text-[11px] font-medium text-slate-700">
                                    Confirm into TestResults?
                                  </span>
                                  <div className="inline-flex gap-1.5">
                                    <button
                                      type="button"
                                      disabled={isBusy}
                                      onClick={() => void handleConfirmApprove(candidate.id)}
                                      className="rounded bg-teal-700 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-teal-800 disabled:opacity-50"
                                    >
                                      {isBusy ? "Confirming..." : "Confirm Approve"}
                                    </button>
                                    <button
                                      type="button"
                                      disabled={isBusy}
                                      onClick={() => setConfirmApproveId(null)}
                                      className="rounded border border-slate-300 px-2 py-1 text-[11px]"
                                    >
                                      Cancel
                                    </button>
                                  </div>
                                </div>
                              ) : rejectingId === candidate.id ? (
                                <div className="inline-flex flex-col items-end gap-1">
                                  <input
                                    aria-label="Rejection reason"
                                    type="text"
                                    value={rejectReason}
                                    onChange={(e) => setRejectReason(e.target.value)}
                                    placeholder="Rejection reason (optional)"
                                    className="w-40 rounded border border-slate-300 px-2 py-1 text-[11px]"
                                  />
                                  <div className="inline-flex gap-1.5">
                                    <button
                                      type="button"
                                      disabled={isBusy}
                                      onClick={() => void handleConfirmReject(candidate.id)}
                                      className="rounded bg-rose-700 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-rose-800 disabled:opacity-50"
                                    >
                                      {isBusy ? "Rejecting..." : "Confirm Reject"}
                                    </button>
                                    <button
                                      type="button"
                                      disabled={isBusy}
                                      onClick={() => {
                                        setRejectingId(null);
                                        setRejectReason("");
                                      }}
                                      className="rounded border border-slate-300 px-2 py-1 text-[11px]"
                                    >
                                      Cancel
                                    </button>
                                  </div>
                                </div>
                              ) : isFinal ? (
                                <span className="text-[11px] text-slate-400">Finalized</span>
                              ) : (
                                <div className="inline-flex flex-wrap justify-end gap-1.5">
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => beginEdit(candidate)}
                                    className="rounded border border-slate-300 px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                                  >
                                    Edit
                                  </button>
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => {
                                      setConfirmApproveId(candidate.id);
                                      setRejectingId(null);
                                      setEditingId(null);
                                    }}
                                    className="rounded border border-teal-300 bg-teal-50 px-2 py-1 text-[11px] font-medium text-teal-800 hover:bg-teal-100 disabled:opacity-50"
                                  >
                                    Approve
                                  </button>
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => {
                                      setRejectingId(candidate.id);
                                      setConfirmApproveId(null);
                                      setEditingId(null);
                                    }}
                                    className="rounded border border-rose-300 px-2 py-1 text-[11px] font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                                  >
                                    Reject
                                  </button>
                                </div>
                              )}
                            </td>
                          ) : null}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* Confirmed Results Section (explicitly separated from OCR candidates) */}
          <div className="space-y-2 border-t border-slate-200 pt-4">
            <h4 className="text-xs font-semibold uppercase tracking-wide text-teal-900">
              Confirmed Laboratory Results ({confirmedResults.length})
            </h4>
            {confirmedResults.length === 0 ? (
              <p className="text-xs text-slate-500">
                No candidates have been explicitly approved into confirmed laboratory results yet.
              </p>
            ) : (
              <div className="overflow-x-auto rounded-lg border border-teal-200 bg-teal-50/30">
                <table className="min-w-full divide-y divide-teal-200 text-left text-xs">
                  <thead className="bg-teal-50 text-teal-900">
                    <tr>
                      <th className="px-3 py-2 font-medium">Parameter</th>
                      <th className="px-3 py-2 font-medium">Confirmed Value</th>
                      <th className="px-3 py-2 font-medium">Unit</th>
                      <th className="px-3 py-2 font-medium">Reference Range</th>
                      <th className="px-3 py-2 font-medium">Verification</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-teal-100 bg-white">
                    {confirmedResults.map((res) => (
                      <tr key={res.id}>
                        <td className="px-3 py-2 font-medium text-slate-900">
                          {res.raw_parameter_name}
                        </td>
                        <td className="px-3 py-2 font-semibold text-slate-900">
                          <div>{res.original_value_text ?? res.numeric_value ?? res.text_value ?? "—"}</div>
                          {res.unit_conversion_applied &&
                          res.standardized_numeric_value !== null &&
                          res.standardized_numeric_value !== undefined ? (
                            <div className="mt-0.5 text-[10px] font-normal text-teal-700">
                              Standardized: {res.standardized_numeric_value}{" "}
                              {res.standardized_unit}
                            </div>
                          ) : null}
                        </td>
                        <td className="px-3 py-2 text-slate-700">
                          {res.original_unit || res.unit || "—"}
                        </td>
                        <td className="px-3 py-2 text-slate-700">
                          {res.reference_range_text || "—"}
                        </td>
                        <td className="px-3 py-2">
                          <div className="flex flex-col gap-1">
                            <Badge variant="normal">Verified TestResult</Badge>
                            {res.approved_by_user_id ? (
                              <span className="font-mono text-[10px] text-slate-500">
                                Approved by {res.approved_by_user_id.slice(0, 8)}...
                              </span>
                            ) : null}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}
