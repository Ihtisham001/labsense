"use client";

import { useState, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { Header } from "@/components/layout/Header";
import { Sidebar } from "@/components/layout/Sidebar";

const PAGE_METADATA: Record<string, { title: string; subtitle: string }> = {
  "/": {
    title: "Dashboard Overview",
    subtitle: "Synthetic demonstration overview of patient records and laboratory quality metrics",
  },
  "/patients": {
    title: "Patient Management",
    subtitle: "Synthetic patient registry, consent state, and quality review flags",
  },
  "/patients/profile": {
    title: "Patient Account & Profile",
    subtitle: "Self-service patient demographic and contact profile management",
  },
  "/invitations": {
    title: "Patient Invitations",
    subtitle: "Organization patient onboarding invitations and expiration tracking",
  },
  "/invitations/accept": {
    title: "Accept Organization Invitation",
    subtitle: "Channel-verified patient onboarding (does not grant clinical consent)",
  },
  "/records": {
    title: "Medical Records",
    subtitle: "Object-storage metadata index and laboratory report extraction pipeline",
  },
  "/analytics": {
    title: "Laboratory Analytics",
    subtitle: "Longitudinal synthetic biomarker tracking and reference-range validation",
  },
  "/settings": {
    title: "Platform Settings",
    subtitle: "Security architecture, consent policies, and API foundation status",
  },
};

export function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);

  if (pathname === "/login") {
    return <>{children}</>;
  }

  const meta = PAGE_METADATA[pathname] ?? {
    title: "LabSense Workspace",
    subtitle: "Intelligent Patient Records & Laboratory Analytics Platform",
  };

  return (
    <div className="flex min-h-screen bg-slate-50 text-slate-900">
      <Sidebar
        collapsed={collapsed}
        onToggleCollapse={() => setCollapsed((prev) => !prev)}
        mobileOpen={mobileOpen}
        onCloseMobile={() => setMobileOpen(false)}
      />

      <div className="flex min-w-0 flex-1 flex-col">
        <Header
          title={meta.title}
          subtitle={meta.subtitle}
          onOpenMobileMenu={() => setMobileOpen(true)}
        />
        <main className="flex-1 px-4 py-6 sm:px-6 lg:px-8">
          <div className="mx-auto max-w-7xl space-y-6">{children}</div>
        </main>
      </div>
    </div>
  );
}
