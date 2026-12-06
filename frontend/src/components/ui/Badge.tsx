import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import type { SyntheticBadgeVariant } from "@/types/labsense";

interface BadgeProps {
  children: ReactNode;
  variant?: SyntheticBadgeVariant;
  className?: string;
}

const VARIANT_CLASSES: Record<SyntheticBadgeVariant, string> = {
  normal: "border-teal-200 bg-teal-50 text-teal-800",
  warning: "border-amber-200 bg-amber-50 text-amber-800",
  alert: "border-rose-200 bg-rose-50 text-rose-800",
  info: "border-blue-200 bg-blue-50 text-blue-800",
  neutral: "border-slate-200 bg-slate-100 text-slate-700",
};

export function Badge({ children, variant = "neutral", className }: BadgeProps) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs font-medium",
        VARIANT_CLASSES[variant],
        className,
      )}
    >
      {children}
    </span>
  );
}
