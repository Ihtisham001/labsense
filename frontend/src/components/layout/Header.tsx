"use client";

import Link from "next/link";
import { Building2, Menu, ShieldCheck, UserCircle2 } from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { useBackendHealth } from "@/hooks/useBackendHealth";
import type { OrganizationRole, OrganizationType } from "@/types/labsense";

interface HeaderProps {
  title: string;
  subtitle: string;
  onOpenMobileMenu: () => void;
}

const ORG_TYPE_LABELS: Record<OrganizationType, string> = {
  diagnostic_lab: "Diagnostic Lab",
  hospital: "Hospital",
  clinic: "Clinic",
};

const ORG_ROLE_LABELS: Record<OrganizationRole, string> = {
  org_admin: "Org Admin",
  doctor: "Doctor",
  laboratory_staff: "Lab Staff",
  viewer: "Viewer",
};

export function Header({ title, subtitle, onOpenMobileMenu }: HeaderProps) {
  const health = useBackendHealth();
  const { user, organizations, activeOrganization, activeOrganizationId, setActiveOrganizationId } =
    useTenantContext();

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
        {user && (
          <div className="flex items-center gap-2 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5">
            <Building2 className="h-4 w-4 shrink-0 text-teal-700" aria-hidden="true" />
            {organizations.length > 0 ? (
              <div className="flex items-center gap-2">
                <select
                  aria-label="Active organization"
                  value={activeOrganizationId ?? ""}
                  onChange={(e) => setActiveOrganizationId(e.target.value || null)}
                  className="max-w-[160px] truncate bg-transparent text-xs font-medium text-slate-900 focus:outline-none sm:max-w-[210px]"
                >
                  {organizations.map((org) => (
                    <option key={org.id} value={org.id}>
                      {org.name} ({ORG_TYPE_LABELS[org.organization_type]})
                    </option>
                  ))}
                </select>
                {activeOrganization && (
                  <Badge variant="info" className="hidden md:inline-flex">
                    {ORG_ROLE_LABELS[activeOrganization.membership_role]}
                  </Badge>
                )}
              </div>
            ) : (
              <span className="text-xs font-medium text-slate-500">No Active Organization</span>
            )}
          </div>
        )}

        <Badge variant={apiBadge.variant} className="hidden sm:inline-flex">
          <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
          {apiBadge.label}
        </Badge>

        {user ? (
          <Link
            href="/login"
            className="flex items-center gap-2.5 rounded-lg border border-slate-200 bg-slate-50/70 px-2.5 py-1.5 hover:bg-slate-100/70"
          >
            <UserCircle2 className="h-6 w-6 text-blue-600" aria-hidden="true" />
            <div className="hidden text-left leading-tight md:block">
              <p className="text-xs font-semibold text-slate-900">{user.full_name}</p>
              <p className="text-[11px] text-slate-500">
                {activeOrganization
                  ? activeOrganization.name
                  : "Authenticated · No Org"}
              </p>
            </div>
          </Link>
        ) : (
          <Link
            href="/login"
            className="flex items-center gap-2 rounded-lg border border-slate-200 bg-slate-50/70 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
          >
            <UserCircle2 className="h-4 w-4 text-blue-600" aria-hidden="true" />
            <span>Sign In</span>
          </Link>
        )}
      </div>
    </header>
  );
}
