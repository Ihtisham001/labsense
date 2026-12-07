import type { Metadata } from "next";
import type { ReactNode } from "react";
import { AppShell } from "@/components/layout/AppShell";
import { TenantProvider } from "@/components/providers/TenantContext";
import "./globals.css";

export const metadata: Metadata = {
  title: "LabSense — Patient Records & Laboratory Analytics",
  description:
    "Intelligent patient records management and laboratory analytics platform (synthetic demonstration environment).",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-slate-50 text-slate-900 antialiased">
        <TenantProvider>
          <AppShell>{children}</AppShell>
        </TenantProvider>
      </body>
    </html>
  );
}
