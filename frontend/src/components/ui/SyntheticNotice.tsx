import { Info } from "lucide-react";

interface SyntheticNoticeProps {
  compact?: boolean;
}

export function SyntheticNotice({ compact = false }: SyntheticNoticeProps) {
  if (compact) {
    return (
      <div className="flex items-center gap-2 rounded-lg border border-blue-200/80 bg-blue-50/70 px-3 py-2 text-xs text-slate-700">
        <Info className="h-4 w-4 shrink-0 text-blue-600" />
        <span>
          <strong className="font-semibold text-slate-900">Synthetic Demo Mode:</strong> Fictional
          data only. LabSense is an information-management and analytics platform, not a diagnostic
          or treatment tool.
        </span>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-1.5 rounded-xl border border-blue-200/80 bg-blue-50/60 px-4 py-3 text-sm text-slate-700 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex items-start gap-2.5 sm:items-center">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-blue-600 sm:mt-0" />
        <p className="leading-snug">
          <span className="font-semibold text-slate-900">Demonstration Environment:</span>{" "}
          All patient profiles, reports, and laboratory trends shown are{" "}
          <span className="font-medium text-blue-900">100% synthetic</span>. LabSense provides
          structured record management and analytics—not medical diagnoses or treatment advice.
        </p>
      </div>
      <span className="shrink-0 self-start rounded-md border border-blue-200 bg-white px-2.5 py-1 text-xs font-semibold text-blue-700 sm:self-center">
        Synthetic Data Only
      </span>
    </div>
  );
}
