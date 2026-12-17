"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AlertTriangle, ClipboardCheck, FileCheck2, Users } from "lucide-react";
import { BiomarkerTrendPanel } from "@/components/analytics/BiomarkerTrendPanel";
import { LabAnalyticsChart } from "@/components/dashboard/LabAnalyticsChart";
import { MetricCard } from "@/components/dashboard/MetricCard";
import { RecentActivityList } from "@/components/dashboard/RecentActivityList";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import {
  DEMO_LAB_SERIES,
  DEMO_METRICS,
  DEMO_RECENT_ACTIVITY,
} from "@/features/demo-data/syntheticData";
import { fetchMyAnalyticsOverview } from "@/lib/api";
import type { PatientAnalyticsOverviewRecord } from "@/types/labsense";

const METRIC_ICONS = {
  patients: Users,
  processed: FileCheck2,
  "awaiting-review": ClipboardCheck,
  "quality-alerts": AlertTriangle,
} as const;

export default function DashboardPage() {
  const { user, activeOrganization } = useTenantContext();
  const [patientOverview, setPatientOverview] = useState<PatientAnalyticsOverviewRecord | null>(
    null,
  );
  const [activeGroupKey, setActiveGroupKey] = useState<string | null>(null);

  useEffect(() => {
    if (!user || user.role !== "patient") {
      let active = true;
      Promise.resolve().then(() => {
        if (!active) return;
        setPatientOverview(null);
        setActiveGroupKey(null);
      });
      return () => {
        active = false;
      };
    }
    const controller = new AbortController();
    fetchMyAnalyticsOverview(
      { organizationId: activeOrganization?.id ?? null },
      controller.signal,
    )
      .then((res) => {
        if (res.total_verified_results > 0) {
          setPatientOverview(res);
          setActiveGroupKey(res.series[0]?.group_key ?? null);
        }
      })
      .catch(() => {
        // Retain synthetic demo fallback cleanly if patient has no verified records yet.
      });
    return () => controller.abort();
  }, [user, activeOrganization?.id]);

  const liveSeries =
    patientOverview && patientOverview.series.length > 0
      ? (patientOverview.series.find((s) => s.group_key === activeGroupKey) ??
        patientOverview.series[0] ??
        null)
      : null;

  return (
    <div className="space-y-6">
      {patientOverview && liveSeries ? (
        <div className="space-y-4">
          <Card className="p-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-sm font-semibold text-slate-900">
                  Verified Longitudinal Biomarker Overview
                </h2>
                <p className="mt-0.5 text-xs text-slate-600">
                  Showing your verified laboratory measurements ({patientOverview.total_verified_results}{" "}
                  results across {patientOverview.canonical_biomarker_count} biomarkers).
                </p>
              </div>
              <Link
                href="/analytics"
                className="rounded-lg bg-teal-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-teal-800"
              >
                Open Full Analytics
              </Link>
            </div>
            <div className="mt-3 flex flex-wrap gap-1.5">
              {patientOverview.series.map((s) => (
                <button
                  key={s.group_key}
                  type="button"
                  onClick={() => setActiveGroupKey(s.group_key)}
                  className={`rounded-md border px-2.5 py-1 text-xs font-medium ${
                    s.group_key === liveSeries.group_key
                      ? "border-teal-700 bg-teal-700 text-white"
                      : "border-slate-200 bg-slate-50 text-slate-700"
                  }`}
                >
                  {s.canonical_code || s.canonical_name}
                </button>
              ))}
            </div>
          </Card>

          <BiomarkerTrendPanel
            key={`${patientOverview.patient_id}:${activeOrganization?.id ?? "self"}:${liveSeries.group_key}`}
            patientId={patientOverview.patient_id}
            organizationId={activeOrganization?.id ?? null}
            series={liveSeries}
          />
        </div>
      ) : (
        <>
          <SyntheticNotice />

          <section
            aria-label="Key demonstration metrics"
            className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4"
          >
            {DEMO_METRICS.map((metric, idx) => {
              const Icon = METRIC_ICONS[metric.id as keyof typeof METRIC_ICONS] ?? Users;
              return <MetricCard key={metric.id} metric={metric} icon={Icon} index={idx} />;
            })}
          </section>

          <section className="grid gap-6 lg:grid-cols-3">
            <div className="lg:col-span-2">
              <LabAnalyticsChart seriesList={DEMO_LAB_SERIES} />
            </div>
            <div className="lg:col-span-1">
              <RecentActivityList items={DEMO_RECENT_ACTIVITY} />
            </div>
          </section>
        </>
      )}
    </div>
  );
}
