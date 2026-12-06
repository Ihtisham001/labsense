"use client";

import { useState } from "react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { cn } from "@/lib/cn";
import type { LabParameterSeries } from "@/types/labsense";

interface LabAnalyticsChartProps {
  seriesList: LabParameterSeries[];
}

export function LabAnalyticsChart({ seriesList }: LabAnalyticsChartProps) {
  const [selectedCode, setSelectedCode] = useState<string>(seriesList[0]?.code ?? "HGB");
  const activeSeries =
    seriesList.find((item) => item.code === selectedCode) ?? seriesList[0];

  if (!activeSeries) {
    return null;
  }

  return (
    <Card className="p-5">
      <div className="flex flex-col gap-4 border-b border-slate-100 pb-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold text-slate-900">{activeSeries.name}</h2>
            <Badge variant="info">Synthetic Cohort</Badge>
          </div>
          <p className="mt-1 text-xs text-slate-500">
            Category: {activeSeries.category} · Reference interval:{" "}
            <span className="font-medium text-slate-700">
              {activeSeries.referenceRangeLabel}
            </span>
          </p>
        </div>

        <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Select lab parameter">
          {seriesList.map((series) => {
            const isSelected = series.code === activeSeries.code;
            return (
              <button
                key={series.code}
                type="button"
                role="tab"
                aria-selected={isSelected}
                onClick={() => setSelectedCode(series.code)}
                className={cn(
                  "rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors",
                  isSelected
                    ? "border-blue-600 bg-blue-600 text-white"
                    : "border-slate-200 bg-slate-50 text-slate-700 hover:bg-slate-100",
                )}
              >
                {series.code}
              </button>
            );
          })}
        </div>
      </div>

      <div className="mt-4 h-72 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart
            data={activeSeries.points}
            margin={{ top: 12, right: 18, left: 0, bottom: 4 }}
          >
            <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
            <XAxis
              dataKey="date"
              tick={{ fill: "#64748B", fontSize: 12 }}
              axisLine={{ stroke: "#CBD5E1" }}
              tickLine={false}
            />
            <YAxis
              tick={{ fill: "#64748B", fontSize: 12 }}
              axisLine={false}
              tickLine={false}
              domain={["auto", "auto"]}
              unit={` ${activeSeries.unit}`}
              width={72}
            />
            <Tooltip
              contentStyle={{
                borderRadius: "8px",
                borderColor: "#E2E8F0",
                boxShadow: "0 4px 12px rgba(15, 23, 42, 0.08)",
                fontSize: "12px",
              }}
            />
            <Legend wrapperStyle={{ fontSize: "12px", paddingTop: "8px" }} />
            <ReferenceLine
              y={activeSeries.referenceHigh}
              stroke="#D97706"
              strokeDasharray="4 4"
              label={{
                value: `Upper Ref (${activeSeries.referenceHigh})`,
                position: "insideTopRight",
                fill: "#B45309",
                fontSize: 11,
              }}
            />
            <ReferenceLine
              y={activeSeries.referenceLow}
              stroke="#64748B"
              strokeDasharray="4 4"
              label={{
                value: `Lower Ref (${activeSeries.referenceLow})`,
                position: "insideBottomRight",
                fill: "#475569",
                fontSize: 11,
              }}
            />
            <Line
              type="monotone"
              dataKey="value"
              name={`Synthetic Patient (${activeSeries.unit})`}
              stroke="#1D63DC"
              strokeWidth={2.5}
              dot={{ r: 4, fill: "#1D63DC", strokeWidth: 2, stroke: "#FFFFFF" }}
              activeDot={{ r: 6 }}
            />
            <Line
              type="monotone"
              dataKey="cohortMedian"
              name={`Synthetic Cohort Median (${activeSeries.unit})`}
              stroke="#0D9488"
              strokeWidth={2}
              strokeDasharray="5 5"
              dot={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>

      <p className="mt-3 border-t border-slate-100 pt-3 text-xs text-slate-500">
        Validation note: {activeSeries.qualityNote}
      </p>
    </Card>
  );
}
