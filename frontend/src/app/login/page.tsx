"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { ArrowRight, FlaskConical, Lock, ShieldAlert } from "lucide-react";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";

export default function LoginPage() {
  const router = useRouter();
  const [rolePreview, setRolePreview] = useState<"doctor" | "lab_technician" | "patient">(
    "doctor",
  );
  const [email, setEmail] = useState("demo.clinician@labsense.local");

  const handleDemoEntry = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    router.push("/");
  };

  return (
    <div className="flex min-h-screen flex-col justify-center bg-slate-50 px-4 py-12 sm:px-6 lg:px-8">
      <div className="mx-auto w-full max-w-md space-y-6">
        <div className="text-center">
          <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-xl bg-blue-600 text-white shadow-xs">
            <FlaskConical className="h-6 w-6" aria-hidden="true" />
          </div>
          <h1 className="mt-4 text-2xl font-semibold tracking-tight text-slate-900">
            Sign in to LabSense
          </h1>
          <p className="mt-1 text-sm text-slate-500">
            Intelligent Patient Records &amp; Laboratory Analytics
          </p>
        </div>

        <Card className="p-6 sm:p-8">
          <div className="mb-5 flex items-start gap-2.5 rounded-lg border border-amber-200 bg-amber-50/80 p-3 text-xs text-amber-900">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber-700" aria-hidden="true" />
            <div>
              <p className="font-semibold">Authentication Planned for Milestone 2</p>
              <p className="mt-0.5 text-amber-800">
                This login screen is a structural UI preview. Real identity verification, session
                tokens, and RBAC enforcement are intentionally deferred until the auth milestone.
              </p>
            </div>
          </div>

          <form onSubmit={handleDemoEntry} className="space-y-4">
            <div>
              <label
                htmlFor="role-preview"
                className="block text-xs font-medium text-slate-700"
              >
                Workspace Role Preview
              </label>
              <select
                id="role-preview"
                value={rolePreview}
                onChange={(e) =>
                  setRolePreview(e.target.value as "doctor" | "lab_technician" | "patient")
                }
                className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
              >
                <option value="doctor">Doctor / Clinical Reviewer</option>
                <option value="lab_technician">Laboratory Quality Analyst</option>
                <option value="patient">Patient Portal (Read-Only)</option>
              </select>
            </div>

            <div>
              <label htmlFor="email" className="block text-xs font-medium text-slate-700">
                Institutional Email (Demo Placeholder)
              </label>
              <input
                id="email"
                type="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                className="mt-1.5 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100"
              />
            </div>

            <div>
              <div className="flex items-center justify-between">
                <label htmlFor="password" className="block text-xs font-medium text-slate-700">
                  Password
                </label>
                <Badge variant="neutral">Disabled in Preview</Badge>
              </div>
              <div className="relative mt-1.5">
                <input
                  id="password"
                  type="password"
                  disabled
                  placeholder="Configured in Milestone 2 (OIDC / MFA)"
                  className="w-full cursor-not-allowed rounded-lg border border-slate-200 bg-slate-100 px-3 py-2 pr-9 text-sm text-slate-500"
                />
                <Lock
                  className="absolute right-3 top-2.5 h-4 w-4 text-slate-400"
                  aria-hidden="true"
                />
              </div>
            </div>

            <button
              type="submit"
              className="flex w-full items-center justify-center gap-2 rounded-lg bg-blue-600 px-4 py-2.5 text-sm font-medium text-white transition-colors hover:bg-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:ring-offset-2"
            >
              Enter Synthetic Demo Workspace
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </button>
          </form>

          <div className="mt-5 border-t border-slate-100 pt-4 text-center text-xs text-slate-500">
            <p>
              Non-diagnostic information platform ·{" "}
              <Link href="/" className="font-medium text-blue-600 hover:underline">
                Return to Overview
              </Link>
            </p>
          </div>
        </Card>
      </div>
    </div>
  );
}
