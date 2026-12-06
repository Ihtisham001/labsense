"use client";

import { Menu, ShieldCheck, UserCircle2 } from "lucide-react";
import { Badge } from "@/components/ui/Badge";
import { useBackendHealth } from "@/hooks/useBackendHealth";

interface HeaderProps {
  title: string;
  subtitle: string;
  onOpenMobileMenu: () => void;
}

export function Header({ title, subtitle, onOpenMobileMenu }: HeaderProps) {
  const health = useBackendHealth();

  const apiBadge =
    health.status === "ok"
      ? { label: "API + DB Ready", variant: "normal" as const }
      : health.status === "degraded"
        ? { label: "API Online · DB Offline", variant: "warning" as const }
        : { label: "Frontend Demo Mode", variant: "info" as const };

  return (
    <header className="sticky top-0 z-30 flex h-16 items-center justify-between border-b border-slate-200 bg-white/95 px-4 backdrop-blur-xs sm:px-6">
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={onOpenMobileMenu}
          aria-label="Open navigation menu"
          className="rounded-lg border border-slate-200 p-2 text-slate-600 hover:bg-slate-50 lg:hidden"
        >
          <Menu className="h-4 w-4" />
        </button>
        <div>
          <h1 className="text-base font-semibold text-slate-900 sm:text-lg">{title}</h1>
          <p className="hidden text-xs text-slate-500 sm:block">{subtitle}</p>
        </div>
      </div>

      <div className="flex items-center gap-3">
        <Badge variant={apiBadge.variant} className="hidden sm:inline-flex">
          <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
          {apiBadge.label}
        </Badge>

        <div className="flex items-center gap-2.5 rounded-lg border border-slate-200 bg-slate-50/70 px-2.5 py-1.5">
          <UserCircle2 className="h-6 w-6 text-blue-600" aria-hidden="true" />
          <div className="hidden text-left leading-tight md:block">
            <p className="text-xs font-semibold text-slate-900">Dr. Meera Iyer</p>
            <p className="text-[11px] text-slate-500">Demo Clinician · Auth Pending</p>
          </div>
        </div>
      </div>
    </header>
  );
}
