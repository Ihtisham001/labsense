"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { AiIntelligencePanel } from "@/components/analytics/AiIntelligencePanel";
import { BiomarkerTrendPanel } from "@/components/analytics/BiomarkerTrendPanel";
import { LongitudinalReportPanel } from "@/components/analytics/LongitudinalReportPanel";
import { LabAnalyticsChart } from "@/components/dashboard/LabAnalyticsChart";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import { DEMO_LAB_SERIES } from "@/features/demo-data/syntheticData";
import {
  ApiRequestError,
  fetchMyAnalyticsOverview,
  fetchPatientAnalyticsOverview,
  fetchTestCategories,
} from "@/lib/api";
import type {
  PatientAnalyticsOverviewRecord,
  TestCategoryRecord,
} from "@/types/labsense";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function AnalyticsWorkspaceContent() {
  const { user, activeOrganization, isLoading: isAuthLoading } = useTenantContext();
  const searchParams = useSearchParams();
  const rawPatientParam = searchParams.get("patientId")?.trim() ?? "";
  const initialPatientId = UUID_PATTERN.test(rawPatientParam) ? rawPatientParam : "";

  const [patientIdInput, setPatientIdInput] = useState(initialPatientId);
  const [loadedPatientId, setLoadedPatientId] = useState(initialPatientId);
  const [categoryFilter, setCategoryFilter] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [selectedGroupKey, setSelectedGroupKey] = useState<string | null>(null);

  const [categories, setCategories] = useState<TestCategoryRecord[]>([]);
  const [overview, setOverview] = useState<PatientAnalyticsOverviewRecord | null>(null);
  const [activeAiSummaryId, setActiveAiSummaryId] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [showDemoPreview, setShowDemoPreview] = useState(false);

  const isPatientUser = user?.role === "patient";
  const activeOrgId = activeOrganization?.id ?? null;
  const hasInvalidDateRange = Boolean(startDate && endDate && startDate > endDate);

  useEffect(() => {
    if (!user) {
      return;
    }
    const controller = new AbortController();
    fetchTestCategories(controller.signal)
      .then((rows) => setCategories(rows))
      .catch(() => undefined);
    return () => controller.abort();
  }, [user]);

  useEffect(() => {
    if (!user) {
      if (isAuthLoading) {
        return;
      }
      let active = true;
      Promise.resolve().then(() => {
        if (!active) return;
        setOverview(null);
        setSelectedGroupKey(null);
        setLoadedPatientId("");
        setErrorMessage(null);
      });
      return () => {
        active = false;
      };
    }
    if (!isPatientUser && !loadedPatientId) {
      return;
    }
    if (hasInvalidDateRange) {
      return;
    }
    const controller = new AbortController();
    async function loadAnalytics() {
      setIsLoading(true);
      setErrorMessage(null);
      try {
        const res = isPatientUser
          ? await fetchMyAnalyticsOverview(
              {
                categorySlug: categoryFilter || undefined,
                startDate: startDate || undefined,
                endDate: endDate || undefined,
                organizationId: activeOrgId,
              },
              controller.signal,
            )
          : await fetchPatientAnalyticsOverview(
              loadedPatientId,
              {
                categorySlug: categoryFilter || undefined,
                startDate: startDate || undefined,
                endDate: endDate || undefined,
                organizationId: activeOrgId,
              },
              controller.signal,
            );
        setOverview(res);
        setSelectedGroupKey((prev) =>
          prev && res.series.some((s) => s.group_key === prev)
            ? prev
            : (res.series[0]?.group_key ?? null),
        );
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setOverview(null);
        setErrorMessage(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load longitudinal biomarker analytics.",
        );
      } finally {
        setIsLoading(false);
      }
    }
    void loadAnalytics();
    return () => controller.abort();
  }, [
    isAuthLoading,
    user,
    isPatientUser,
    loadedPatientId,
    categoryFilter,
    startDate,
    endDate,
    hasInvalidDateRange,
    activeOrgId,
  ]);

  const activeSeries =
    overview?.series.find((s) => s.group_key === selectedGroupKey) ?? overview?.series[0] ?? null;

  const handleLoadPatient = (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = patientIdInput.trim();
    if (!UUID_PATTERN.test(cleaned)) {
      setErrorMessage("Enter a valid consented patient UUID to view longitudinal analytics.");
      return;
    }
    setErrorMessage(null);
    setLoadedPatientId(cleaned);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-slate-900">
            Longitudinal Biomarker Analytics
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Tracks verified laboratory measurements across dates and laboratories with explicit
            unit compatibility, lab reference intervals, and non-diagnostic mathematical patterns.
          </p>
        </div>

        <button
          type="button"
          onClick={() => setShowDemoPreview((prev) => !prev)}
          className="rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          {showDemoPreview ? "Hide Synthetic Demo Preview" : "Show Synthetic Demo Preview"}
        </button>
      </div>

      {!isAuthLoading && !user ? (
        <div className="space-y-6">
          <SyntheticNotice compact />
          <Card className="p-5">
            <div className="flex flex-wrap items-center justify-between gap-4">
              <div>
                <h2 className="text-sm font-semibold text-slate-900">
                  Sign in to view verified patient trajectories
                </h2>
                <p className="mt-1 text-xs text-slate-600">
                  Below is the synthetic demonstration preview. Sign in to view consented patient or
                  personal verified laboratory history.
                </p>
              </div>
              <Link
                href="/login"
                className="rounded-lg bg-teal-700 px-4 py-2 text-xs font-medium text-white hover:bg-teal-800"
              >
                Sign In
              </Link>
            </div>
          </Card>
          <LabAnalyticsChart seriesList={DEMO_LAB_SERIES} />
        </div>
      ) : (
        <>
          {showDemoPreview ? (
            <div className="space-y-4 rounded-xl border border-slate-200 bg-slate-50/70 p-4">
              <SyntheticNotice compact />
              <LabAnalyticsChart seriesList={DEMO_LAB_SERIES} />
            </div>
          ) : null}

          <Card className="p-4">
            <div className="space-y-3">
              {!isPatientUser ? (
                <form
                  onSubmit={handleLoadPatient}
                  className="flex flex-wrap items-center gap-2 border-b border-slate-100 pb-3"
                >
                  <input
                    type="text"
                    aria-label="Patient UUID for longitudinal analytics"
                    value={patientIdInput}
                    onChange={(e) => setPatientIdInput(e.target.value)}
                    placeholder="Enter consented Patient UUID..."
                    className="min-w-72 flex-1 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
                  />
                  <button
                    type="submit"
                    className="rounded-lg bg-teal-700 px-4 py-1.5 text-xs font-medium text-white hover:bg-teal-800"
                  >
                    Load Patient Trends
                  </button>
                </form>
              ) : null}

              <div className="flex flex-wrap items-center gap-3 text-xs">
                <label className="flex items-center gap-1.5 text-slate-700">
                  <span>From</span>
                  <input
                    type="date"
                    aria-label="Filter start date"
                    value={startDate}
                    onChange={(e) => setStartDate(e.target.value)}
                    className="rounded border border-slate-300 px-2 py-1"
                  />
                </label>
                <label className="flex items-center gap-1.5 text-slate-700">
                  <span>To</span>
                  <input
                    type="date"
                    aria-label="Filter end date"
                    value={endDate}
                    onChange={(e) => setEndDate(e.target.value)}
                    className="rounded border border-slate-300 px-2 py-1"
                  />
                </label>
                {(startDate || endDate || categoryFilter) ? (
                  <button
                    type="button"
                    onClick={() => {
                      setStartDate("");
                      setEndDate("");
                      setCategoryFilter("");
                    }}
                    className="rounded border border-slate-300 px-2.5 py-1 text-slate-600 hover:bg-slate-50"
                  >
                    Clear Filters
                  </button>
                ) : null}
              </div>

              <div className="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  onClick={() => setCategoryFilter("")}
                  className={`rounded-full px-3 py-1 text-xs font-medium ${
                    categoryFilter === ""
                      ? "bg-teal-700 text-white"
                      : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                  }`}
                >
                  All Categories
                </button>
                {categories.map((cat) => (
                  <button
                    key={cat.slug}
                    type="button"
                    onClick={() => setCategoryFilter(cat.slug)}
                    className={`rounded-full px-3 py-1 text-xs font-medium ${
                      categoryFilter === cat.slug
                        ? "bg-teal-700 text-white"
                        : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                    }`}
                  >
                    {cat.name}
                  </button>
                ))}
              </div>
            </div>
          </Card>

          {hasInvalidDateRange || errorMessage ? (
            <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
              {hasInvalidDateRange ? "Filter start date cannot be after end date." : errorMessage}
            </div>
          ) : null}

          {isLoading ? (
            <Card className="p-6 text-xs text-slate-500">
              Loading verified longitudinal biomarker data...
            </Card>
          ) : overview ? (
            <div className="space-y-6">
              <div className="rounded-lg border border-blue-200 bg-blue-50/60 px-4 py-2.5 text-xs text-blue-900">
                <strong>Scope:</strong>{" "}
                {overview.scope_mode === "patient_self_multi_lab"
                  ? "Patient Self-Access (multi-laboratory)"
                  : `Organization Scoped (${activeOrganization?.name || overview.scope_organization_id})`}{" "}
                · {overview.non_diagnostic_disclaimer}
              </div>

              <div className="grid gap-4 sm:grid-cols-3">
                <Card className="p-4">
                  <div className="text-xs text-slate-500">Verified Measurements</div>
                  <div className="mt-1 text-2xl font-semibold text-slate-900">
                    {overview.total_verified_results}
                  </div>
                </Card>
                <Card className="p-4">
                  <div className="text-xs text-slate-500">Canonical Biomarkers</div>
                  <div className="mt-1 text-2xl font-semibold text-slate-900">
                    {overview.canonical_biomarker_count}
                  </div>
                </Card>
                <Card className="p-4">
                  <div className="text-xs text-slate-500">Mathematical Flags</div>
                  <div className="mt-1 text-2xl font-semibold text-slate-900">
                    {overview.flags.length}
                  </div>
                </Card>
              </div>

              {overview.series.length === 0 ? (
                <Card className="p-6 text-xs text-slate-600">
                  No verified canonical laboratory measurements exist for this patient and filter
                  window yet. Pending or unconfirmed OCR candidates are intentionally excluded until
                  explicitly approved in{" "}
                  <Link href="/records" className="font-medium text-teal-700 underline">
                    Medical Records
                  </Link>
                  .
                </Card>
              ) : (
                <div className="grid gap-6 lg:grid-cols-12">
                  <Card className="p-4 lg:col-span-4">
                    <h2 className="mb-3 text-xs font-semibold uppercase tracking-wide text-slate-700">
                      Tracked Biomarkers ({overview.series.length})
                    </h2>
                    <div className="space-y-2">
                      {overview.series.map((s) => {
                        const selected = s.group_key === activeSeries?.group_key;
                        return (
                          <button
                            key={s.group_key}
                            type="button"
                            onClick={() => setSelectedGroupKey(s.group_key)}
                            className={`w-full rounded-lg border p-3 text-left text-xs transition-colors ${
                              selected
                                ? "border-teal-600 bg-teal-50/70"
                                : "border-slate-200 bg-white hover:bg-slate-50"
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-semibold text-slate-900">
                                {s.canonical_name}
                              </span>
                              <span className="font-mono text-[11px] text-slate-500">
                                {s.canonical_code || "UNMAPPED"}
                              </span>
                            </div>
                            <div className="mt-1 flex items-center justify-between gap-2 text-[11px] text-slate-600">
                              <span>
                                Latest:{" "}
                                <strong>
                                  {s.latest_measurement?.original_value_text}{" "}
                                  {s.latest_measurement?.original_unit}
                                </strong>
                              </span>
                              <span>{s.measurement_count} pts</span>
                            </div>
                            {s.flags.length > 0 ? (
                              <div className="mt-1">
                                <Badge variant="warning">{s.flags.length} flag(s)</Badge>
                              </div>
                            ) : null}
                          </button>
                        );
                      })}
                    </div>
                  </Card>

                  <div className="lg:col-span-8">
                    {activeSeries ? (
                      <BiomarkerTrendPanel
                        key={`${overview.patient_id}:${activeOrgId ?? "self"}:${activeSeries.group_key}`}
                        patientId={overview.patient_id}
                        organizationId={activeOrgId}
                        series={activeSeries}
                      />
                    ) : null}
                  </div>
                </div>
              )}

              {overview.unmapped_results.length > 0 ? (
                <Card className="p-5">
                  <h2 className="text-sm font-semibold text-slate-900">
                    Unmapped Historical Verified Results ({overview.unmapped_results.length})
                  </h2>
                  <p className="mt-0.5 text-xs text-slate-500">
                    Preserved verbatim without forced canonical merging.
                  </p>
                  <div className="mt-3 overflow-x-auto">
                    <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                      <thead className="bg-slate-50 text-slate-600">
                        <tr>
                          <th className="px-3 py-2 font-medium">Date</th>
                          <th className="px-3 py-2 font-medium">Printed Name</th>
                          <th className="px-3 py-2 font-medium">Value & Unit</th>
                          <th className="px-3 py-2 font-medium">Laboratory</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100 bg-white">
                        {overview.unmapped_results.map((u) => (
                          <tr key={u.result_id}>
                            <td className="px-3 py-2">{u.measurement_date.slice(0, 10)}</td>
                            <td className="px-3 py-2 font-medium text-slate-900">
                              {u.raw_parameter_name}
                            </td>
                            <td className="px-3 py-2">
                              {u.original_value_text} {u.original_unit}
                            </td>
                            <td className="px-3 py-2 text-slate-600">{u.laboratory_name}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </Card>
              ) : null}

              <AiIntelligencePanel
                patientId={overview.patient_id}
                isPatientSelf={isPatientUser}
                organizationId={activeOrgId}
                categorySlug={categoryFilter || undefined}
                filterStartDate={startDate}
                filterEndDate={endDate}
                onActiveSummaryChange={setActiveAiSummaryId}
              />

              <LongitudinalReportPanel
                patientId={overview.patient_id}
                isPatientSelf={isPatientUser}
                organizationId={activeOrgId}
                categorySlug={categoryFilter || undefined}
                filterStartDate={startDate}
                filterEndDate={endDate}
                overview={overview}
                activeAiSummaryId={activeAiSummaryId}
              />
            </div>
          ) : !isPatientUser ? (
            <Card className="p-6 text-xs text-slate-600">
              Enter a consented patient UUID above (or navigate from{" "}
              <Link href="/patients" className="font-medium text-teal-700 underline">
                Patients
              </Link>
              ) to view verified longitudinal biomarker trends.
            </Card>
          ) : null}
        </>
      )}
    </div>
  );
}

export default function AnalyticsPage() {
  return (
    <Suspense
      fallback={<div className="p-6 text-sm text-slate-500">Loading longitudinal analytics...</div>}
    >
      <AnalyticsWorkspaceContent />
    </Suspense>
  );
}
