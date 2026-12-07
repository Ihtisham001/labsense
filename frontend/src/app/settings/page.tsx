"use client";

import { Database, KeyRound, Lock, ShieldCheck } from "lucide-react";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import { useBackendHealth } from "@/hooks/useBackendHealth";
import { getApiBaseUrl } from "@/lib/api";

export default function SettingsPage() {
  const health = useBackendHealth();

  return (
    <div className="space-y-6">
      <SyntheticNotice compact />

      <div className="grid gap-6 lg:grid-cols-2">
        <Card className="p-5">
          <div className="flex items-center gap-2.5 border-b border-slate-100 pb-4">
            <Database className="h-5 w-5 text-blue-600" aria-hidden="true" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">
                Backend &amp; Database Connectivity
              </h2>
              <p className="text-xs text-slate-500">Live runtime probe to FastAPI foundation</p>
            </div>
          </div>

          <dl className="mt-4 space-y-3 text-sm">
            <div className="flex items-center justify-between">
              <dt className="text-slate-600">Configured API Base URL</dt>
              <dd className="font-mono text-xs text-slate-900">{getApiBaseUrl()}</dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-slate-600">API Health Status</dt>
              <dd>
                <Badge
                  variant={
                    health.status === "ok"
                      ? "normal"
                      : health.status === "degraded"
                        ? "warning"
                        : "neutral"
                  }
                >
                  {health.status}
                </Badge>
              </dd>
            </div>
            <div className="flex items-center justify-between">
              <dt className="text-slate-600">PostgreSQL Status</dt>
              <dd>
                <Badge variant={health.database === "connected" ? "normal" : "neutral"}>
                  {health.database}
                </Badge>
              </dd>
            </div>
          </dl>
        </Card>

        <Card className="p-5">
          <div className="flex items-center gap-2.5 border-b border-slate-100 pb-4">
            <ShieldCheck className="h-5 w-5 text-teal-600" aria-hidden="true" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">
                Security &amp; Compliance Roadmap
              </h2>
              <p className="text-xs text-slate-500">
                Planned controls documented in /docs/security-and-compliance.md
              </p>
            </div>
          </div>

          <ul className="mt-4 space-y-3 text-sm text-slate-700">
            <li className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-2">
                <KeyRound className="h-4 w-4 text-slate-400" aria-hidden="true" />
                JWT + Argon2id Authentication &amp; RBAC
              </span>
              <Badge variant="normal">Active</Badge>
            </li>
            <li className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-2">
                <Lock className="h-4 w-4 text-slate-400" aria-hidden="true" />
                Encrypted Object Storage (Presigned URLs)
              </span>
              <Badge variant="info">Milestone 3</Badge>
            </li>
            <li className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-2">
                <ShieldCheck className="h-4 w-4 text-slate-400" aria-hidden="true" />
                Tenant Isolation, Consent Enforcement &amp; Audit Logs
              </span>
              <Badge variant="normal">Active</Badge>
            </li>
          </ul>
        </Card>
      </div>
    </div>
  );
}
