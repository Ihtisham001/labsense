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
import { ApiRequestError, compareBiomarkerMeasurements } from "@/lib/api";
import type {
  BiomarkerComparisonRecord,
  BiomarkerSeriesSummaryRecord,
} from "@/types/labsense";

interface BiomarkerTrendPanelProps {
  patientId: string;
  organizationId?: string | null;
  series: BiomarkerSeriesSummaryRecord;
}

interface ChartPoint {
  dateLabel: string;
  fullDate: string;
  value: number;
  originalValue: string;
  originalUnit: string;
  labName: string;
  position: string;
}

function positionBadgeVariant(pos: string) {
  if (pos === "above_reference" || pos === "below_reference") {
    return "warning" as const;
  }
  if (pos === "within_reference") {
    return "normal" as const;
  }
  return "neutral" as const;
}

function normalizeChartUnit(raw: string | null | undefined): string | null {
  if (!raw) {
    return null;
  }
  const collapsed = raw.trim().replace(/\s+/g, " ").toLowerCase();
  return collapsed ? collapsed.replace(/µ/g, "u") : null;
}

export function BiomarkerTrendPanel({
  patientId,
  organizationId,
  series,
}: BiomarkerTrendPanelProps) {
  const [prevResultId, setPrevResultId] = useState<string>("");
  const [latestResultId, setLatestResultId] = useState<string>("");
  const [customComparison, setCustomComparison] = useState<BiomarkerComparisonRecord | null>(null);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [isComparing, setIsComparing] = useState(false);

  const chartData: ChartPoint[] = series.measurements
    .filter((m) => m.chart_compatible && m.comparable_numeric_value !== null)
    .map((m) => ({
      dateLabel: m.measurement_date.slice(0, 10),
      fullDate: m.measurement_date,
      value: Number(m.comparable_numeric_value),
      originalValue: m.original_value_text,
      originalUnit: m.original_unit,
      labName: m.laboratory_name,
      position: m.reference_evaluation.position,
    }))
    .filter((pt) => Number.isFinite(pt.value));

  const activeInterval = series.active_reference_interval;
  const intervalMatchesChartUnit =
    normalizeChartUnit(activeInterval?.unit) !== null &&
    normalizeChartUnit(activeInterval?.unit) === normalizeChartUnit(series.display_unit);
  const canRenderBounds =
    series.unit_compatible &&
    activeInterval !== null &&
    activeInterval.status === "evaluated" &&
    intervalMatchesChartUnit &&
    (activeInterval.reference_low !== null || activeInterval.reference_high !== null);

  const refLow =
    canRenderBounds && activeInterval?.reference_low !== null
      ? Number(activeInterval.reference_low)
      : null;
  const refHigh =
    canRenderBounds && activeInterval?.reference_high !== null
      ? Number(activeInterval.reference_high)
      : null;

  const shownComparison = customComparison ?? series.comparison;

  const handleCompareCustom = async () => {
    if (!series.parameter_id || !prevResultId || !latestResultId) {
      return;
    }
    setIsComparing(true);
    setCompareError(null);
    try {
      const res = await compareBiomarkerMeasurements(patientId, series.parameter_id, {
        previousResultId: prevResultId,
        latestResultId: latestResultId,
        organizationId,
      });
      setCustomComparison(res);
    } catch (err) {
      setCompareError(
        err instanceof ApiRequestError ? err.message : "Unable to compare selected measurements.",
      );
    } finally {
      setIsComparing(false);
    }
  };

  return (
    <div className="space-y-5">
      <Card className="p-5">
        <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-base font-semibold text-slate-900">{series.canonical_name}</h2>
              {series.canonical_code ? <Badge variant="info">{series.canonical_code}</Badge> : null}
              {series.category ? <Badge variant="neutral">{series.category}</Badge> : null}
            </div>
            <p className="mt-1 text-xs text-slate-600">
              {series.measurement_count} verified{" "}
              {series.measurement_count === 1 ? "measurement" : "measurements"}
              {series.display_unit ? ` · Display unit: ${series.display_unit}` : ""}
            </p>
          </div>

          {activeInterval ? (
            <div className="text-right text-xs">
              <Badge
                variant={
                  activeInterval.status === "evaluated"
                    ? positionBadgeVariant(activeInterval.position)
                    : "neutral"
                }
              >
                Interval:{" "}
                {activeInterval.status === "evaluated"
                  ? `${activeInterval.reference_text || `${activeInterval.reference_low ?? "—"} – ${activeInterval.reference_high ?? "—"}`} ${activeInterval.unit || ""}`
                  : activeInterval.status}
              </Badge>
              {activeInterval.laboratory_name ? (
                <div className="mt-1 text-[11px] text-slate-500">
                  Source: {activeInterval.laboratory_name} ({activeInterval.source})
                </div>
              ) : null}
            </div>
          ) : null}
        </div>

        {!series.unit_compatible && series.unit_incompatibility_reason ? (
          <div className="mt-4 rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-xs text-amber-900">
            <strong>Chart Combination Disabled:</strong> {series.unit_incompatibility_reason}
          </div>
        ) : null}

        {activeInterval && activeInterval.status !== "evaluated" ? (
          <div className="mt-3 rounded-lg border border-slate-200 bg-slate-50 px-3.5 py-2 text-xs text-slate-700">
            <strong>Reference Interval Notice:</strong> {activeInterval.rationale}
          </div>
        ) : null}

        {chartData.length > 0 && series.unit_compatible ? (
          <div className="mt-4 h-72 w-full">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 12, right: 18, left: 0, bottom: 4 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" vertical={false} />
                <XAxis
                  dataKey="dateLabel"
                  tick={{ fill: "#64748B", fontSize: 12 }}
                  axisLine={{ stroke: "#CBD5E1" }}
                  tickLine={false}
                />
                <YAxis
                  tick={{ fill: "#64748B", fontSize: 12 }}
                  axisLine={false}
                  tickLine={false}
                  domain={["auto", "auto"]}
                  unit={series.display_unit ? ` ${series.display_unit}` : ""}
                  width={78}
                />
                <Tooltip
                  formatter={(value: unknown, _name: unknown, item: { payload?: ChartPoint }) => {
                    const pt = item?.payload;
                    if (!pt) {
                      return [String(value), series.canonical_name];
                    }
                    return [
                      `${value} ${series.display_unit || ""} (Printed: ${pt.originalValue} ${pt.originalUnit} · ${pt.labName})`,
                      series.canonical_name,
                    ];
                  }}
                />
                <Legend wrapperStyle={{ fontSize: "12px", paddingTop: "8px" }} />
                {refHigh !== null && Number.isFinite(refHigh) ? (
                  <ReferenceLine
                    y={refHigh}
                    stroke="#D97706"
                    strokeDasharray="4 4"
                    label={{
                      value: `Upper Ref (${refHigh})`,
                      position: "insideTopRight",
                      fill: "#B45309",
                      fontSize: 11,
                    }}
                  />
                ) : null}
                {refLow !== null && Number.isFinite(refLow) ? (
                  <ReferenceLine
                    y={refLow}
                    stroke="#64748B"
                    strokeDasharray="4 4"
                    label={{
                      value: `Lower Ref (${refLow})`,
                      position: "insideBottomRight",
                      fill: "#475569",
                      fontSize: 11,
                    }}
                  />
                ) : null}
                <Line
                  type="monotone"
                  dataKey="value"
                  name={`${series.canonical_name} (${series.display_unit || ""})`}
                  stroke="#0F766E"
                  strokeWidth={2.5}
                  dot={{ r: 4 }}
                  activeDot={{ r: 6 }}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        ) : (
          <div className="mt-4 rounded-lg border border-dashed border-slate-300 bg-slate-50 p-4 text-xs text-slate-600">
            No plottable unit-compatible numeric series available for this biomarker in the selected
            window. Individual measurements remain listed below.
          </div>
        )}
      </Card>

      {/* Historical Comparison Card */}
      {shownComparison ? (
        <Card className="p-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="text-sm font-semibold text-slate-900">Historical Comparison</h3>
              <p className="mt-0.5 text-xs text-slate-500">
                {shownComparison.interpretation_disclaimer}
              </p>
            </div>
            <Badge variant="neutral">{shownComparison.comparison_status}</Badge>
          </div>

          {shownComparison.comparison_status === "compared" &&
          shownComparison.previous_measurement &&
          shownComparison.latest_measurement ? (
            <div className="mt-4 grid gap-3 sm:grid-cols-3">
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                <div className="text-slate-500">Previous Measurement</div>
                <div className="mt-1 text-base font-semibold text-slate-900">
                  {shownComparison.previous_measurement.original_value_text}{" "}
                  {shownComparison.previous_measurement.original_unit}
                </div>
                <div className="mt-0.5 text-[11px] text-slate-500">
                  {shownComparison.previous_measurement.measurement_date.slice(0, 10)} ·{" "}
                  {shownComparison.previous_measurement.laboratory_name}
                </div>
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs">
                <div className="text-slate-500">Latest / Target Measurement</div>
                <div className="mt-1 text-base font-semibold text-slate-900">
                  {shownComparison.latest_measurement.original_value_text}{" "}
                  {shownComparison.latest_measurement.original_unit}
                </div>
                <div className="mt-0.5 text-[11px] text-slate-500">
                  {shownComparison.latest_measurement.measurement_date.slice(0, 10)} ·{" "}
                  {shownComparison.latest_measurement.laboratory_name}
                </div>
              </div>

              <div className="rounded-lg border border-teal-200 bg-teal-50/60 p-3 text-xs">
                <div className="text-teal-900">Numerical Difference ({shownComparison.direction})</div>
                <div className="mt-1 text-base font-semibold text-teal-950">
                  {Number(shownComparison.absolute_difference) > 0 ? "+" : ""}
                  {shownComparison.absolute_difference} {shownComparison.comparable_unit || ""}
                </div>
                <div className="mt-0.5 text-[11px] text-teal-800">
                  {shownComparison.percentage_change !== null
                    ? `${Number(shownComparison.percentage_change) > 0 ? "+" : ""}${shownComparison.percentage_change}% change`
                    : shownComparison.percentage_change_note || "Percentage change N/A"}
                </div>
              </div>
            </div>
          ) : (
            <p className="mt-3 text-xs text-slate-600">
              {shownComparison.percentage_change_note ||
                "At least two unit-compatible numeric measurements are required for quantitative comparison."}
            </p>
          )}

          {series.parameter_id && series.measurements.length >= 2 ? (
            <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3 text-xs">
              <span className="font-medium text-slate-700">Compare custom dates:</span>
              <select
                aria-label="Compare earlier measurement"
                value={prevResultId}
                onChange={(e) => setPrevResultId(e.target.value)}
                className="rounded border border-slate-300 bg-white px-2 py-1"
              >
                <option value="">-- Earlier measurement --</option>
                {series.measurements.map((m) => (
                  <option key={m.result_id} value={m.result_id}>
                    {m.measurement_date.slice(0, 10)} ({m.original_value_text} {m.original_unit} ·{" "}
                    {m.laboratory_name})
                  </option>
                ))}
              </select>
              <select
                aria-label="Compare later measurement"
                value={latestResultId}
                onChange={(e) => setLatestResultId(e.target.value)}
                className="rounded border border-slate-300 bg-white px-2 py-1"
              >
                <option value="">-- Later measurement --</option>
                {series.measurements.map((m) => (
                  <option key={m.result_id} value={m.result_id}>
                    {m.measurement_date.slice(0, 10)} ({m.original_value_text} {m.original_unit} ·{" "}
                    {m.laboratory_name})
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={isComparing || !prevResultId || !latestResultId}
                onClick={() => void handleCompareCustom()}
                className="rounded bg-teal-700 px-3 py-1 font-medium text-white hover:bg-teal-800 disabled:opacity-50"
              >
                {isComparing ? "Comparing..." : "Compare"}
              </button>
              {customComparison ? (
                <button
                  type="button"
                  onClick={() => setCustomComparison(null)}
                  className="rounded border border-slate-300 px-2 py-1 text-slate-600"
                >
                  Reset
                </button>
              ) : null}
              {compareError ? <span className="text-rose-700">{compareError}</span> : null}
            </div>
          ) : null}
        </Card>
      ) : null}

      {/* Unusual Pattern Indicators */}
      {series.flags.length > 0 ? (
        <Card className="p-5">
          <h3 className="text-sm font-semibold text-slate-900">
            Mathematical Pattern Indicators ({series.flags.length})
          </h3>
          <div className="mt-3 space-y-2.5">
            {series.flags.map((flag) => (
              <div
                key={flag.flag_id}
                className="rounded-lg border border-amber-200 bg-amber-50/50 p-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-amber-950">{flag.title}</span>
                  <Badge variant={flag.severity === "attention" ? "warning" : "info"}>
                    {flag.flag_type}
                  </Badge>
                </div>
                <p className="mt-1 text-slate-800">{flag.explanation}</p>
                <p className="mt-1 text-[11px] text-slate-500">
                  Rule: {flag.rule_basis} · {flag.non_diagnostic_notice}
                </p>
              </div>
            ))}
          </div>
        </Card>
      ) : null}

      {/* Historical Measurements Table */}
      <Card className="overflow-hidden">
        <div className="border-b border-slate-200 px-5 py-3">
          <h3 className="text-sm font-semibold text-slate-900">Verified Historical Measurements</h3>
        </div>
        <div className="overflow-x-auto">
          <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                <th className="px-4 py-2.5 font-medium">Date</th>
                <th className="px-4 py-2.5 font-medium">Original Result</th>
                <th className="px-4 py-2.5 font-medium">Comparable Value</th>
                <th className="px-4 py-2.5 font-medium">Laboratory Source</th>
                <th className="px-4 py-2.5 font-medium">Interval Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 bg-white">
              {[...series.measurements].reverse().map((m) => (
                <tr key={m.result_id}>
                  <td className="px-4 py-2.5 text-slate-800">
                    <div className="font-medium">{m.measurement_date.slice(0, 10)}</div>
                    <div className="text-[10px] text-slate-400">via {m.measurement_date_source}</div>
                  </td>
                  <td className="px-4 py-2.5 font-semibold text-slate-900">
                    {m.original_value_text} {m.original_unit}
                    {m.printed_flag ? (
                      <span className="ml-1.5">
                        <Badge variant="warning">{m.printed_flag}</Badge>
                      </span>
                    ) : null}
                  </td>
                  <td className="px-4 py-2.5 text-slate-700">
                    {m.chart_compatible && m.comparable_numeric_value !== null ? (
                      <div>
                        <span>
                          {m.comparable_numeric_value} {m.comparable_unit}
                          {m.unit_conversion_applied ? (
                            <span className="ml-1 text-[10px] text-teal-700">(converted)</span>
                          ) : null}
                        </span>
                        {m.unit_conversion_applied &&
                        m.conversion_provenance &&
                        typeof m.conversion_provenance.formula_description === "string" ? (
                          <div className="mt-0.5 text-[10px] text-slate-500">
                            {m.conversion_provenance.formula_description}
                          </div>
                        ) : null}
                      </div>
                    ) : (
                      <span className="text-slate-400">{m.unit_compatibility_note}</span>
                    )}
                  </td>
                  <td className="px-4 py-2.5 text-slate-700">
                    <div>{m.laboratory_name}</div>
                    <div className="font-mono text-[10px] text-slate-400">{m.report_code}</div>
                  </td>
                  <td className="px-4 py-2.5">
                    <Badge variant={positionBadgeVariant(m.reference_evaluation.position)}>
                      {m.reference_evaluation.position}
                    </Badge>
                    <div className="mt-0.5 text-[10px] text-slate-500">
                      {m.reference_evaluation.reference_text ||
                        (m.reference_evaluation.reference_low !== null ||
                        m.reference_evaluation.reference_high !== null
                          ? `${m.reference_evaluation.reference_low ?? "—"} – ${m.reference_evaluation.reference_high ?? "—"} ${m.reference_evaluation.unit || ""}`
                          : m.reference_evaluation.rationale)}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
