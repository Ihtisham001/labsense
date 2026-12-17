"use client";

import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  BookOpen,
  FileSearch,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Trash2,
} from "lucide-react";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import {
  ApiRequestError,
  deleteAiSummary,
  generateMyAiSummary,
  generatePatientAiSummary,
  listMyAiSummaries,
  listPatientAiSummaries,
} from "@/lib/api";
import type {
  AiEvidenceCategory,
  AiGroundedStatementRecord,
  AiSourceReferenceRecord,
  AiSummaryRecord,
} from "@/types/labsense";

interface AiIntelligencePanelProps {
  patientId: string;
  isPatientSelf: boolean;
  organizationId?: string | null;
  categorySlug?: string;
  filterStartDate?: string;
  filterEndDate?: string;
  onActiveSummaryChange?: (summaryId: string | null) => void;
}

const EVIDENCE_BADGE_MAP: Record<
  AiEvidenceCategory,
  { label: string; variant: "normal" | "warning" | "neutral" | "info" }
> = {
  observed_data: { label: "Observed Data", variant: "normal" },
  mathematical_flag: { label: "Mathematical Flag", variant: "warning" },
  missing_or_uncertain: { label: "Missing / Uncertain", variant: "neutral" },
  general_educational_information: { label: "General Education", variant: "info" },
};

function SourceCitationPills({
  resultIds,
  flagIds,
  refLookup,
}: {
  resultIds: string[];
  flagIds?: string[];
  refLookup: Map<string, AiSourceReferenceRecord>;
}) {
  if (resultIds.length === 0 && (!flagIds || flagIds.length === 0)) {
    return null;
  }

  return (
    <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
      {resultIds.map((rid) => {
        const ref = refLookup.get(rid);
        return (
          <span
            key={rid}
            title={`Verified Result ID: ${rid}`}
            className="inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-2 py-0.5 text-slate-700"
          >
            <FileSearch className="h-3 w-3 text-teal-700" />
            {ref ? (
              <span>
                {ref.measurement_date.slice(0, 10)} · {ref.test_name}:{" "}
                <strong>
                  {ref.original_value_text} {ref.original_unit}
                </strong>{" "}
                ({ref.laboratory_name})
              </span>
            ) : (
              <span className="font-mono">{rid.slice(0, 8)}</span>
            )}
          </span>
        );
      })}
      {flagIds?.map((fid) => (
        <span
          key={fid}
          className="inline-flex items-center rounded border border-amber-200 bg-amber-50 px-2 py-0.5 font-mono text-amber-800"
        >
          Flag: {fid}
        </span>
      ))}
    </div>
  );
}

function StatementSection({
  heading,
  emptyText,
  items,
  refLookup,
}: {
  heading: string;
  emptyText: string;
  items: AiGroundedStatementRecord[];
  refLookup: Map<string, AiSourceReferenceRecord>;
}) {
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-3.5">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">
        {heading}
      </h3>
      {items.length === 0 ? (
        <p className="mt-2 text-xs text-slate-500">{emptyText}</p>
      ) : (
        <div className="mt-2.5 space-y-2.5">
          {items.map((item, idx) => {
            const badgeCfg = EVIDENCE_BADGE_MAP[item.evidence_category];
            return (
              <div
                key={`${heading}-${idx}-${item.title}`}
                className="rounded-md border border-slate-100 bg-slate-50/50 p-2.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-slate-900">{item.title}</span>
                  <Badge variant={badgeCfg.variant}>{badgeCfg.label}</Badge>
                </div>
                <p className="mt-1 text-xs leading-relaxed text-slate-700">{item.statement}</p>
                <SourceCitationPills
                  resultIds={item.source_result_ids}
                  flagIds={item.source_flag_ids}
                  refLookup={refLookup}
                />
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

export function AiIntelligencePanel({
  patientId,
  isPatientSelf,
  organizationId,
  categorySlug,
  filterStartDate = "",
  filterEndDate = "",
  onActiveSummaryChange,
}: AiIntelligencePanelProps) {
  const [activeSummary, setActiveSummary] = useState<AiSummaryRecord | null>(null);
  const [isLoadingInitial, setIsLoadingInitial] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);
  const [isDeleting, setIsDeleting] = useState(false);
  const [showSourceTable, setShowSourceTable] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const hasInvalidDateRange = Boolean(
    filterStartDate && filterEndDate && filterStartDate > filterEndDate,
  );

  useEffect(() => {
    if (!patientId) {
      return;
    }
    const controller = new AbortController();
    Promise.resolve()
      .then(() => {
        setIsLoadingInitial(true);
        return isPatientSelf
          ? listMyAiSummaries({ limit: 1, organizationId }, controller.signal)
          : listPatientAiSummaries(patientId, { limit: 1, organizationId }, controller.signal);
      })
      .then((res) => {
        const latest = res.items[0] ?? null;
        setActiveSummary(latest);
        onActiveSummaryChange?.(latest?.id ?? null);
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setActiveSummary(null);
        onActiveSummaryChange?.(null);
      })
      .finally(() => {
        setIsLoadingInitial(false);
      });

    return () => controller.abort();
  }, [patientId, isPatientSelf, organizationId, onActiveSummaryChange]);

  const refLookup = useMemo(() => {
    const map = new Map<string, AiSourceReferenceRecord>();
    if (activeSummary) {
      for (const ref of activeSummary.source_references) {
        map.set(ref.result_id, ref);
      }
    }
    return map;
  }, [activeSummary]);

  const handleGenerate = async () => {
    if (hasInvalidDateRange) {
      setErrorMessage("Start date cannot be after end date.");
      return;
    }
    setIsGenerating(true);
    setErrorMessage(null);
    try {
      const payload = {
        category_slug: categorySlug || undefined,
        start_date: filterStartDate || undefined,
        end_date: filterEndDate || undefined,
      };
      const created = isPatientSelf
        ? await generateMyAiSummary(payload, organizationId)
        : await generatePatientAiSummary(patientId, payload, organizationId);
      setActiveSummary(created);
      onActiveSummaryChange?.(created.id);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to generate AI laboratory summary.",
      );
    } finally {
      setIsGenerating(false);
    }
  };

  const handleDelete = async () => {
    if (!activeSummary) {
      return;
    }
    setIsDeleting(true);
    setErrorMessage(null);
    try {
      await deleteAiSummary(activeSummary.id, organizationId);
      setActiveSummary(null);
      onActiveSummaryChange?.(null);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to delete generated AI summary.",
      );
    } finally {
      setIsDeleting(false);
    }
  };

  return (
    <Card className="p-5">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
        <div className="flex items-start gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-indigo-50 text-indigo-700">
            <Sparkles className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-slate-900">
              AI-Assisted Laboratory Intelligence
            </h2>
            <p className="mt-0.5 text-xs text-slate-600">
              Evidence-grounded analytical and educational summary built strictly from verified
              measurements. Never treats AI statements as verified test results.
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={isGenerating || isDeleting || hasInvalidDateRange}
            onClick={() => void handleGenerate()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-700 px-3.5 py-2 text-xs font-medium text-white hover:bg-indigo-800 disabled:opacity-50"
          >
            {isGenerating ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                <span>Generating AI Summary...</span>
              </>
            ) : activeSummary ? (
              <>
                <RefreshCw className="h-3.5 w-3.5" />
                <span>Regenerate Summary</span>
              </>
            ) : (
              <>
                <Sparkles className="h-3.5 w-3.5" />
                <span>Generate AI Summary</span>
              </>
            )}
          </button>
          {activeSummary ? (
            <button
              type="button"
              disabled={isDeleting || isGenerating}
              onClick={() => void handleDelete()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              <Trash2 className="h-3.5 w-3.5 text-rose-600" />
              <span>{isDeleting ? "Deleting..." : "Delete"}</span>
            </button>
          ) : null}
        </div>
      </div>

      <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50/70 px-3.5 py-2.5 text-xs text-amber-950">
        <div className="flex items-start gap-2">
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" />
          <div>
            <strong>Educational Support Notice:</strong> AI-generated explanations are strictly
            non-diagnostic, exclude unverified OCR candidates, never provide diagnoses or treatment
            advice, and remain clearly separated from verified laboratory measurements.
          </div>
        </div>
      </div>

      {errorMessage ? (
        <div className="mt-3 flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-xs text-rose-800">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{errorMessage}</span>
        </div>
      ) : null}

      {isLoadingInitial ? (
        <div className="mt-4 flex items-center gap-2 text-xs text-slate-500">
          <Loader2 className="h-4 w-4 animate-spin" />
          <span>Checking saved AI summaries...</span>
        </div>
      ) : activeSummary ? (
        <div className="mt-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2 text-[11px] text-slate-600">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono font-semibold text-slate-800">
                {activeSummary.summary_identifier}
              </span>
              <span>·</span>
              <span>
                Provider: <strong>{activeSummary.provider_name}</strong> (
                {activeSummary.model_name})
              </span>
              <span>·</span>
              <span>
                {activeSummary.measurement_count} verified measurements · {activeSummary.flag_count}{" "}
                flags
              </span>
            </div>
            <span>
              Generated {activeSummary.generated_at.slice(0, 16).replace("T", " ")} UTC · Retains
              until {activeSummary.retention_expires_at.slice(0, 10)}
            </span>
          </div>

          <StatementSection
            heading="1. Overall Laboratory History"
            emptyText="No verified history summary available."
            items={[activeSummary.summary.overall_summary]}
            refLookup={refLookup}
          />

          <div className="grid gap-4 lg:grid-cols-2">
            <StatementSection
              heading="2. Verified Measurements"
              emptyText="No verified laboratory measurements found in this scope."
              items={activeSummary.summary.important_measurements}
              refLookup={refLookup}
            />
            <StatementSection
              heading="3. Measurements Outside Reference Intervals"
              emptyText="No verified measurements fell outside evaluated reference intervals."
              items={activeSummary.summary.outside_reference_measurements}
              refLookup={refLookup}
            />
            <StatementSection
              heading="4. Historical Mathematical Comparisons"
              emptyText="No comparable multi-date numeric series available in this scope."
              items={activeSummary.summary.historical_changes}
              refLookup={refLookup}
            />
            <StatementSection
              heading="5. Mathematical Pattern Flags (Non-Diagnostic)"
              emptyText="No mathematical screening flags triggered for this dataset."
              items={activeSummary.summary.mathematical_pattern_flags}
              refLookup={refLookup}
            />
          </div>

          <StatementSection
            heading="6. Missing Data & Reference Interval Limitations"
            emptyText="No missing reference intervals, incompatible units, or sparse-history gaps flagged."
            items={activeSummary.summary.missing_data_and_limitations}
            refLookup={refLookup}
          />

          <div className="rounded-lg border border-indigo-200 bg-indigo-50/40 p-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <BookOpen className="h-4 w-4 text-indigo-700" />
                <h3 className="text-xs font-semibold uppercase tracking-wide text-indigo-950">
                  7. General Educational Explanations (Not Patient-Specific Diagnoses)
                </h3>
              </div>
              <Badge variant="info">General Educational Information Only</Badge>
            </div>
            {activeSummary.summary.educational_explanations.length === 0 ? (
              <p className="mt-2 text-xs text-slate-600">
                No canonical biomarkers available for general educational descriptions.
              </p>
            ) : (
              <div className="mt-2.5 grid gap-2.5 sm:grid-cols-2">
                {activeSummary.summary.educational_explanations.map((edu, idx) => (
                  <div
                    key={`${edu.canonical_code || edu.test_name}-${idx}`}
                    className="rounded-md border border-indigo-100 bg-white p-2.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-slate-900">{edu.test_name}</span>
                      {edu.canonical_code ? (
                        <span className="font-mono text-[10px] text-slate-500">
                          {edu.canonical_code}
                        </span>
                      ) : null}
                    </div>
                    <p className="mt-1 text-xs leading-relaxed text-slate-700">
                      {edu.explanation}
                    </p>
                  </div>
                ))}
              </div>
            )}
          </div>

          {activeSummary.source_references.length > 0 ? (
            <div className="rounded-lg border border-slate-200 bg-white p-3.5">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-slate-800">
                  Verified Source Measurement Provenance ({activeSummary.source_references.length})
                </span>
                <button
                  type="button"
                  onClick={() => setShowSourceTable((prev) => !prev)}
                  className="text-xs font-medium text-teal-700 hover:underline"
                >
                  {showSourceTable ? "Hide Source Table" : "Inspect All Source References"}
                </button>
              </div>
              {showSourceTable ? (
                <div className="mt-2.5 overflow-x-auto">
                  <table className="min-w-full divide-y divide-slate-200 text-left text-[11px]">
                    <thead className="bg-slate-50 text-slate-600">
                      <tr>
                        <th className="px-2.5 py-1.5 font-medium">Result ID</th>
                        <th className="px-2.5 py-1.5 font-medium">Date</th>
                        <th className="px-2.5 py-1.5 font-medium">Test</th>
                        <th className="px-2.5 py-1.5 font-medium">Verified Value</th>
                        <th className="px-2.5 py-1.5 font-medium">Interval Status</th>
                        <th className="px-2.5 py-1.5 font-medium">Laboratory</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 bg-white">
                      {activeSummary.source_references.map((ref) => (
                        <tr key={ref.result_id}>
                          <td className="px-2.5 py-1.5 font-mono text-slate-500">
                            {ref.result_id.slice(0, 8)}
                          </td>
                          <td className="px-2.5 py-1.5">{ref.measurement_date.slice(0, 10)}</td>
                          <td className="px-2.5 py-1.5 font-medium text-slate-900">
                            {ref.test_name}
                          </td>
                          <td className="px-2.5 py-1.5">
                            {ref.original_value_text} {ref.original_unit}
                          </td>
                          <td className="px-2.5 py-1.5">
                            {ref.reference_position} ({ref.reference_status})
                          </td>
                          <td className="px-2.5 py-1.5 text-slate-600">
                            {ref.laboratory_name} ({ref.report_code})
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : (
        <div className="mt-4 rounded-lg border border-dashed border-slate-200 bg-slate-50/50 p-4 text-xs text-slate-600">
          Click <strong>Generate AI Summary</strong> above to create a traceable, non-diagnostic
          educational summary of the currently scoped verified laboratory measurements.
        </div>
      )}
    </Card>
  );
}
