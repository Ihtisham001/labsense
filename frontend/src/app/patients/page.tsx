"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { Building2, MailPlus, Search, ShieldCheck, UserCheck } from "lucide-react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import { DEMO_PATIENTS } from "@/features/demo-data/syntheticData";
import type { SyntheticPatientRecord } from "@/types/labsense";

function consentBadgeVariant(status: SyntheticPatientRecord["consentStatus"]) {
  switch (status) {
    case "Granted":
      return "normal" as const;
    case "Pending Renewal":
      return "warning" as const;
    case "Revoked":
      return "alert" as const;
  }
}

export default function PatientsPage() {
  const { activeOrganization, user } = useTenantContext();
  const [query, setQuery] = useState("");
  const [consentFilter, setConsentFilter] = useState<string>("all");

  const filteredPatients = useMemo(() => {
    return DEMO_PATIENTS.filter((patient) => {
      const matchesQuery =
        patient.displayName.toLowerCase().includes(query.toLowerCase()) ||
        patient.mrn.toLowerCase().includes(query.toLowerCase());
      const matchesConsent =
        consentFilter === "all" || patient.consentStatus === consentFilter;
      return matchesQuery && matchesConsent;
    });
  }, [query, consentFilter]);

  return (
    <div className="space-y-6">
      <SyntheticNotice compact />

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs text-slate-600 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
        <div className="flex items-center gap-2">
          <Building2 className="h-4 w-4 text-teal-700" aria-hidden="true" />
          {activeOrganization ? (
            <span>
              Active Organization Context:{" "}
              <strong className="font-semibold text-slate-900">
                {activeOrganization.name}
              </strong>{" "}
              ({activeOrganization.membership_role})
            </span>
          ) : user ? (
            <span>Authenticated without an active organization membership.</span>
          ) : (
            <span>Viewing synthetic demonstration data only (no backend patient records loaded).</span>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Link
            href="/patients/profile"
            className="inline-flex items-center gap-1 font-medium text-blue-600 hover:underline"
          >
            <UserCheck className="h-3.5 w-3.5" aria-hidden="true" />
            My Profile
          </Link>
          <Link
            href="/invitations/accept"
            className="inline-flex items-center gap-1 font-medium text-blue-600 hover:underline"
          >
            <MailPlus className="h-3.5 w-3.5" aria-hidden="true" />
            Accept Invitation
          </Link>
          <span className="inline-flex items-center gap-1.5 text-teal-800">
            <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
            Backend consent &amp; tenant isolation enforced
          </span>
        </div>
      </div>

      <Card className="p-5">
        <div className="flex flex-col gap-3 border-b border-slate-100 pb-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="text-base font-semibold text-slate-900">
              Synthetic Patient Registry
            </h2>
            <p className="text-xs text-slate-500">
              Showing {filteredPatients.length} of {DEMO_PATIENTS.length} fictional profiles
            </p>
          </div>

          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <div className="relative">
              <Search
                className="absolute left-3 top-2.5 h-4 w-4 text-slate-400"
                aria-hidden="true"
              />
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Filter by MRN or demo name..."
                aria-label="Filter synthetic patients"
                className="w-full rounded-lg border border-slate-200 bg-white py-2 pl-9 pr-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100 sm:w-64"
              />
            </div>

            <select
              value={consentFilter}
              onChange={(e) => setConsentFilter(e.target.value)}
              aria-label="Filter by consent status"
              className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-700 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
            >
              <option value="all">All Consent States</option>
              <option value="Granted">Granted</option>
              <option value="Pending Renewal">Pending Renewal</option>
              <option value="Revoked">Revoked</option>
            </select>
          </div>
        </div>

        <div className="mt-4 overflow-x-auto">
          <table className="w-full min-w-[680px] text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-xs font-semibold uppercase tracking-wide text-slate-500">
                <th className="py-3 pr-4">Synthetic MRN</th>
                <th className="py-3 pr-4">Demonstration Profile</th>
                <th className="py-3 pr-4">DOB / Sex</th>
                <th className="py-3 pr-4">Consent Status</th>
                <th className="py-3 pr-4">Reports</th>
                <th className="py-3">Quality Review</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {filteredPatients.map((patient) => (
                <tr key={patient.id} className="hover:bg-slate-50/70">
                  <td className="py-3.5 pr-4 font-mono text-xs font-medium text-blue-700">
                    {patient.mrn}
                  </td>
                  <td className="py-3.5 pr-4">
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-slate-900">{patient.displayName}</span>
                      <Badge variant="neutral">Synthetic</Badge>
                    </div>
                  </td>
                  <td className="py-3.5 pr-4 text-slate-600">
                    {patient.dateOfBirth} · {patient.sex}
                  </td>
                  <td className="py-3.5 pr-4">
                    <Badge variant={consentBadgeVariant(patient.consentStatus)}>
                      {patient.consentStatus}
                    </Badge>
                  </td>
                  <td className="py-3.5 pr-4 text-slate-600">
                    {patient.reportsCount} ({patient.lastReportDate})
                  </td>
                  <td className="py-3.5">
                    <Badge
                      variant={patient.qualityFlag === "Verified" ? "normal" : "warning"}
                    >
                      {patient.qualityFlag}
                    </Badge>
                  </td>
                </tr>
              ))}
              {filteredPatients.length === 0 && (
                <tr>
                  <td colSpan={6} className="py-8 text-center text-sm text-slate-500">
                    No synthetic demonstration profiles match your filter.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
