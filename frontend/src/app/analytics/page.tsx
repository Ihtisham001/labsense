"use client";

import { LabAnalyticsChart } from "@/components/dashboard/LabAnalyticsChart";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import { DEMO_LAB_SERIES } from "@/features/demo-data/syntheticData";

function computeSeriesSummary(values: number[], low: number, high: number) {
  const min = Math.min(...values);
  const max = Math.max(...values);
  const mean = values.reduce((acc, v) => acc + v, 0) / values.length;
  const outOfRange = values.filter((v) => v < low || v > high).length;
  return {
    min: min.toFixed(1),
    max: max.toFixed(1),
    mean: mean.toFixed(2),
    outOfRange,
  };
}

export default function AnalyticsPage() {
  return (
    <div className="space-y-6">
      <SyntheticNotice compact />

      <LabAnalyticsChart seriesList={DEMO_LAB_SERIES} />

      <section aria-label="Synthetic parameter statistical summaries" className="grid gap-4 md:grid-cols-3">
        {DEMO_LAB_SERIES.map((series) => {
          const stats = computeSeriesSummary(
            series.points.map((p) => p.value),
            series.referenceLow,
            series.referenceHigh,
          );

          return (
            <Card key={series.code} className="p-5">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <p className="font-mono text-xs font-semibold text-blue-700">{series.code}</p>
                  <h3 className="mt-0.5 text-sm font-semibold text-slate-900">{series.category}</h3>
                </div>
                <Badge variant={stats.outOfRange > 0 ? "warning" : "normal"}>
                  {stats.outOfRange} out-of-range
                </Badge>
              </div>

              <dl className="mt-4 grid grid-cols-3 gap-2 border-t border-slate-100 pt-3 text-center">
                <div>
                  <dt className="text-[11px] text-slate-500">Min</dt>
                  <dd className="text-sm font-semibold text-slate-900">
                    {stats.min} <span className="text-xs font-normal text-slate-500">{series.unit}</span>
                  </dd>
                </div>
                <div>
                  <dt className="text-[11px] text-slate-500">Mean</dt>
                  <dd className="text-sm font-semibold text-slate-900">
                    {stats.mean} <span className="text-xs font-normal text-slate-500">{series.unit}</span>
                  </dd>
                </div>
                <div>
                  <dt className="text-[11px] text-slate-500">Max</dt>
                  <dd className="text-sm font-semibold text-slate-900">
                    {stats.max} <span className="text-xs font-normal text-slate-500">{series.unit}</span>
                  </dd>
                </div>
              </dl>

              <p className="mt-3 text-xs text-slate-500">
                Reference: {series.referenceRangeLabel}
              </p>
            </Card>
          );
        })}
      </section>
    </div>
  );
}
