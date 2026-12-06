"use client";

import { AlertTriangle, ClipboardCheck, FileCheck2, Users } from "lucide-react";
import { LabAnalyticsChart } from "@/components/dashboard/LabAnalyticsChart";
import { MetricCard } from "@/components/dashboard/MetricCard";
import { RecentActivityList } from "@/components/dashboard/RecentActivityList";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import {
  DEMO_LAB_SERIES,
  DEMO_METRICS,
  DEMO_RECENT_ACTIVITY,
} from "@/features/demo-data/syntheticData";

const METRIC_ICONS = {
  patients: Users,
  processed: FileCheck2,
  "awaiting-review": ClipboardCheck,
  "quality-alerts": AlertTriangle,
} as const;

export default function DashboardPage() {
  return (
    <div className="space-y-6">
      <SyntheticNotice />

      <section aria-label="Key demonstration metrics" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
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
    </div>
  );
}
