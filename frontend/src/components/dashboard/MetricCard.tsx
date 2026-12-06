"use client";

import { motion } from "framer-motion";
import type { LucideIcon } from "lucide-react";
import { Card } from "@/components/ui/Card";
import { cn } from "@/lib/cn";
import type { DashboardMetric } from "@/types/labsense";

interface MetricCardProps {
  metric: DashboardMetric;
  icon: LucideIcon;
  index?: number;
}

const TONE_STYLES: Record<
  DashboardMetric["tone"],
  { iconBg: string; iconColor: string; deltaColor: string }
> = {
  blue: {
    iconBg: "bg-blue-50 border-blue-100",
    iconColor: "text-blue-600",
    deltaColor: "text-blue-700",
  },
  teal: {
    iconBg: "bg-teal-50 border-teal-100",
    iconColor: "text-teal-600",
    deltaColor: "text-teal-700",
  },
  amber: {
    iconBg: "bg-amber-50 border-amber-100",
    iconColor: "text-amber-600",
    deltaColor: "text-amber-700",
  },
  rose: {
    iconBg: "bg-rose-50 border-rose-100",
    iconColor: "text-rose-600",
    deltaColor: "text-rose-700",
  },
};

export function MetricCard({ metric, icon: Icon, index = 0 }: MetricCardProps) {
  const styles = TONE_STYLES[metric.tone];

  return (
    <motion.div
      initial={{ opacity: 0, y: 8 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2, delay: index * 0.04 }}
    >
      <Card className="p-5">
        <div className="flex items-start justify-between gap-3">
          <div>
            <p className="text-sm font-medium text-slate-600">{metric.label}</p>
            <p className="mt-2 text-3xl font-semibold tracking-tight text-slate-900">
              {metric.value.toLocaleString()}
            </p>
          </div>
          <div
            className={cn(
              "flex h-10 w-10 shrink-0 items-center justify-center rounded-lg border",
              styles.iconBg,
            )}
          >
            <Icon className={cn("h-5 w-5", styles.iconColor)} aria-hidden="true" />
          </div>
        </div>
        <div className="mt-3 flex flex-col gap-0.5 border-t border-slate-100 pt-3">
          <p className="text-xs text-slate-500">{metric.sublabel}</p>
          <p className={cn("text-xs font-medium", styles.deltaColor)}>{metric.deltaLabel}</p>
        </div>
      </Card>
    </motion.div>
  );
}
