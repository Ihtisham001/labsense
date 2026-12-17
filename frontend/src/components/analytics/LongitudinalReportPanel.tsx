"use client";

import { useEffect, useState } from "react";
import { Download, FileCheck2, FileText, Loader2 } from "lucide-react";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import {
  ApiRequestError,
  downloadGeneratedReportBlob,
  generateMyLongitudinalReport,
  generatePatientLongitudinalReport,
  listMyGeneratedReports,
  listPatientGeneratedReports,
} from "@/lib/api";
import type {
  GeneratedReportRecord,
  PatientAnalyticsOverviewRecord,
} from "@/types/labsense";

interface LongitudinalReportPanelProps {
  patientId: string;
  isPatientSelf: boolean;
  organizationId?: string | null;
  categorySlug?: string;
  filterStartDate?: string;
  filterEndDate?: string;
  overview: PatientAnalyticsOverviewRecord;
  activeAiSummaryId?: string | null;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function triggerBrowserDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export function LongitudinalReportPanel({
  patientId,
  isPatientSelf,
  organizationId,
  categorySlug,
  filterStartDate = "",
  filterEndDate = "",
  overview,
  activeAiSummaryId = null,
}: LongitudinalReportPanelProps) {
  const [reportTitle, setReportTitle] = useState("LabSense Longitudinal Laboratory Report");
  const [customStartDate, setCustomStartDate] = useState<string | null>(null);
  const [customEndDate, setCustomEndDate] = useState<string | null>(null);
  const [includeAiSummary, setIncludeAiSummary] = useState(true);
  const [history, setHistory] = useState<GeneratedReportRecord[]>([]);
  const [isLoadingHistory, setIsLoadingHistory] = useState(false);
  const [isGenerating, setIsGenerating] = useState(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [actionMessage, setActionMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const reportStartDate = customStartDate ?? filterStartDate;
  const reportEndDate = customEndDate ?? filterEndDate;

  const hasInvalidDateRange = Boolean(
    reportStartDate && reportEndDate && reportStartDate > reportEndDate,
  );

  useEffect(() => {
    if (!patientId) {
      return;
    }
    const controller = new AbortController();
    Promise.resolve()
      .then(() => {
        setIsLoadingHistory(true);
        return isPatientSelf
          ? listMyGeneratedReports({ limit: 15, organizationId }, controller.signal)
          : listPatientGeneratedReports(patientId, { limit: 15, organizationId }, controller.signal);
      })
      .then((res) => {
        setHistory(res.items);
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setHistory([]);
      })
      .finally(() => {
        setIsLoadingHistory(false);
      });

    return () => controller.abort();
  }, [patientId, isPatientSelf, organizationId]);

  const handleDownloadReport = async (report: GeneratedReportRecord) => {
    setDownloadingId(report.id);
    setErrorMessage(null);
    try {
      const { blob, filename } = await downloadGeneratedReportBlob(report.id, organizationId);
      triggerBrowserDownload(blob, filename || report.filename);
      setActionMessage(`Downloaded PDF report ${report.report_identifier}.`);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Unable to download the longitudinal PDF report.",
      );
    } finally {
      setDownloadingId(null);
    }
  };

  const handleGenerateAndDownload = async (e: React.FormEvent) => {
    e.preventDefault();
    if (hasInvalidDateRange) {
      setErrorMessage("Report start date cannot be after end date.");
      return;
    }

    setIsGenerating(true);
    setErrorMessage(null);
    setActionMessage(null);
    try {
      const payload = {
        title: reportTitle.trim() || undefined,
        category_slug: categorySlug || undefined,
        start_date: reportStartDate || undefined,
        end_date: reportEndDate || undefined,
        include_ai_summary_id:
          includeAiSummary && activeAiSummaryId ? activeAiSummaryId : undefined,
      };
      const created = isPatientSelf
        ? await generateMyLongitudinalReport(payload, organizationId)
        : await generatePatientLongitudinalReport(patientId, payload, organizationId);

      setHistory((prev) => [created, ...prev.filter((item) => item.id !== created.id)]);
      setActionMessage(
        `Generated report ${created.report_identifier} (${created.measurement_count} verified measurements).`,
      );

      const { blob, filename } = await downloadGeneratedReportBlob(created.id, organizationId);
      triggerBrowserDownload(blob, filename || created.filename);
    } catch (err) {
      setErrorMessage(
        err instanceof ApiRequestError
          ? err.message
          : "Failed to generate longitudinal laboratory PDF report.",
      );
    } finally {
      setIsGenerating(false);
    }
  };

  const conversionCount = overview.series.reduce(
    (sum, s) => sum + s.measurements.filter((m) => m.unit_conversion_applied).length,
    0,
  );

  return (
    <Card className="p-5">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
        <div className="flex items-start gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-teal-50 text-teal-700">
            <FileText className="h-5 w-5" />
          </div>
          <div>
            <h2 className="text-base font-semibold text-slate-900">
              Longitudinal Laboratory PDF Report
            </h2>
            <p className="mt-0.5 text-xs text-slate-600">
              Generate an authenticated, non-diagnostic PDF summary from confirmed measurements,
              evaluated intervals, conversion provenance, and mathematical indicators.
            </p>
          </div>
        </div>
        <Badge variant="normal">Verified Measurements Only</Badge>
      </div>

      <div className="mt-4 rounded-lg border border-teal-200 bg-teal-50/60 px-3.5 py-2.5 text-xs text-teal-950">
        <div className="flex items-center gap-1.5 font-semibold">
          <FileCheck2 className="h-4 w-4 text-teal-700" />
          <span>Included Report Sections Preview</span>
        </div>
        <ul className="mt-1.5 grid gap-1 text-[11px] text-teal-900 sm:grid-cols-2">
          <li>
            • Verified Results: <strong>{overview.total_verified_results}</strong> measurements
            across <strong>{overview.canonical_biomarker_count}</strong> canonical biomarkers
          </li>
          <li>
            • Reference Evaluations &amp; Provenance: <strong>{conversionCount}</strong>{" "}
            unit-converted records traced
          </li>
          <li>
            • Mathematical Pattern Indicators: <strong>{overview.flags.length}</strong>{" "}
            non-diagnostic observations
          </li>
          <li>
            • Unconfirmed OCR Guard: pending, edited, and rejected candidates strictly excluded
          </li>
        </ul>
      </div>

      <form onSubmit={(e) => void handleGenerateAndDownload(e)} className="mt-4 space-y-3">
        <div className="grid gap-3 sm:grid-cols-4">
          <label className="text-xs text-slate-700 sm:col-span-2">
            <span className="mb-1 block font-medium">Report Title</span>
            <input
              type="text"
              aria-label="Report title"
              maxLength={200}
              value={reportTitle}
              onChange={(e) => setReportTitle(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-1.5 text-xs"
            />
          </label>
          <label className="text-xs text-slate-700">
            <span className="mb-1 block font-medium">Report Start Date</span>
            <input
              type="date"
              aria-label="Report start date"
              value={reportStartDate}
              onChange={(e) => setCustomStartDate(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
            />
          </label>
          <label className="text-xs text-slate-700">
            <span className="mb-1 block font-medium">Report End Date</span>
            <input
              type="date"
              aria-label="Report end date"
              value={reportEndDate}
              onChange={(e) => setCustomEndDate(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs"
            />
          </label>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1">
            <span className="block text-[11px] text-slate-500">
              Category scope: <strong>{categorySlug || "All Categories"}</strong> · Downloads are
              individually authorized &amp; audited.
            </span>
            {activeAiSummaryId ? (
              <label className="inline-flex items-center gap-2 text-xs text-slate-700">
                <input
                  type="checkbox"
                  checked={includeAiSummary}
                  onChange={(e) => setIncludeAiSummary(e.target.checked)}
                  className="rounded border-slate-300 text-teal-700 focus:ring-teal-600"
                />
                <span>Include active AI educational summary section (non-diagnostic)</span>
              </label>
            ) : null}
          </div>
          <button
            type="submit"
            disabled={isGenerating || hasInvalidDateRange}
            className="inline-flex items-center gap-2 rounded-lg bg-teal-700 px-4 py-2 text-xs font-medium text-white hover:bg-teal-800 disabled:opacity-50"
          >
            {isGenerating ? (
              <>
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                <span>Generating PDF...</span>
              </>
            ) : (
              <>
                <Download className="h-3.5 w-3.5" />
                <span>Generate &amp; Download PDF</span>
              </>
            )}
          </button>
        </div>
      </form>

      {hasInvalidDateRange || errorMessage ? (
        <div className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2 text-xs text-rose-800">
          {hasInvalidDateRange
            ? "Report start date cannot be after end date."
            : errorMessage}
        </div>
      ) : null}

      {actionMessage ? (
        <div className="mt-3 rounded-lg border border-emerald-200 bg-emerald-50 px-3.5 py-2 text-xs text-emerald-900">
          {actionMessage}
        </div>
      ) : null}

      <div className="mt-5 border-t border-slate-100 pt-4">
        <div className="mb-2 flex items-center justify-between">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-700">
            Generated Report History ({history.length})
          </h3>
          {isLoadingHistory ? (
            <span className="text-[11px] text-slate-400">Refreshing history...</span>
          ) : null}
        </div>

        {history.length === 0 ? (
          <p className="text-xs text-slate-500">
            No longitudinal PDF reports have been generated in this scope yet.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 text-slate-600">
                <tr>
                  <th className="px-3 py-2 font-medium">Report ID</th>
                  <th className="px-3 py-2 font-medium">Generated At</th>
                  <th className="px-3 py-2 font-medium">Window</th>
                  <th className="px-3 py-2 font-medium">Contents</th>
                  <th className="px-3 py-2 font-medium">Size</th>
                  <th className="px-3 py-2 font-medium text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 bg-white">
                {history.map((rpt) => (
                  <tr key={rpt.id}>
                    <td className="px-3 py-2 font-mono text-[11px] font-medium text-slate-900">
                      <div>{rpt.report_identifier}</div>
                      <div className="font-sans text-[10px] font-normal text-slate-500">
                        {rpt.title}
                      </div>
                    </td>
                    <td className="px-3 py-2 text-slate-700">
                      {rpt.generated_at.slice(0, 16).replace("T", " ")} UTC
                    </td>
                    <td className="px-3 py-2 text-slate-600">
                      {rpt.start_date || rpt.end_date
                        ? `${rpt.start_date ?? "Earliest"} -> ${rpt.end_date ?? "Latest"}`
                        : "All verified"}
                    </td>
                    <td className="px-3 py-2 text-slate-700">
                      {rpt.measurement_count} pts · {rpt.biomarker_count} tests
                    </td>
                    <td className="px-3 py-2 text-slate-600">
                      {formatBytes(rpt.file_size_bytes)}
                    </td>
                    <td className="px-3 py-2 text-right">
                      <button
                        type="button"
                        disabled={downloadingId === rpt.id}
                        onClick={() => void handleDownloadReport(rpt)}
                        className="inline-flex items-center gap-1 rounded border border-slate-300 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        <Download className="h-3 w-3" />
                        <span>{downloadingId === rpt.id ? "Downloading..." : "Download"}</span>
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Card>
  );
}
