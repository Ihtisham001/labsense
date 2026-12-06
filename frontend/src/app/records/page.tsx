import { FileText, HardDrive } from "lucide-react";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import { DEMO_DOCUMENTS } from "@/features/demo-data/syntheticData";
import type { SyntheticMedicalDocument } from "@/types/labsense";

function statusVariant(status: SyntheticMedicalDocument["processingStatus"]) {
  switch (status) {
    case "Extracted":
      return "normal" as const;
    case "Awaiting Review":
      return "warning" as const;
    case "Quality Alert":
      return "alert" as const;
  }
}

export default function MedicalRecordsPage() {
  return (
    <div className="space-y-6">
      <SyntheticNotice compact />

      <Card className="border-teal-200/80 bg-teal-50/50 p-4">
        <div className="flex items-start gap-3">
          <HardDrive className="mt-0.5 h-5 w-5 shrink-0 text-teal-700" aria-hidden="true" />
          <div className="text-xs leading-relaxed text-slate-700 sm:text-sm">
            <span className="font-semibold text-slate-900">
              Object-Storage Architecture Rule:
            </span>{" "}
            Uploaded medical PDFs and scans are indexed in PostgreSQL by{" "}
            <code className="rounded bg-white px-1.5 py-0.5 font-mono text-xs text-teal-900">
              object_storage_key
            </code>{" "}
            and SHA-256 checksum only. Document binaries will reside in encrypted external object
            storage (planned milestone), never inside database columns.
          </div>
        </div>
      </Card>

      <Card className="p-5">
        <div className="flex flex-col gap-2 border-b border-slate-100 pb-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="text-base font-semibold text-slate-900">
              Medical Document Metadata Index
            </h2>
            <p className="text-xs text-slate-500">
              Synthetic document records demonstrating metadata &amp; extraction status tracking
            </p>
          </div>
          <Badge variant="info">OCR &amp; Upload Pipeline: Future Milestone</Badge>
        </div>

        <div className="mt-4 overflow-x-auto">
          <table className="w-full min-w-[740px] text-left text-sm">
            <thead>
              <tr className="border-b border-slate-200 text-xs font-semibold uppercase tracking-wide text-slate-500">
                <th className="py-3 pr-4">Document</th>
                <th className="py-3 pr-4">Patient</th>
                <th className="py-3 pr-4">Type / Size</th>
                <th className="py-3 pr-4">Object Storage Key</th>
                <th className="py-3 pr-4">Pipeline Status</th>
                <th className="py-3">Indexed At</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {DEMO_DOCUMENTS.map((doc) => (
                <tr key={doc.id} className="hover:bg-slate-50/70">
                  <td className="py-3.5 pr-4">
                    <div className="flex items-center gap-2">
                      <FileText className="h-4 w-4 shrink-0 text-blue-600" aria-hidden="true" />
                      <span className="font-medium text-slate-900">{doc.filename}</span>
                    </div>
                  </td>
                  <td className="py-3.5 pr-4">
                    <div className="text-slate-900">{doc.patientName}</div>
                    <div className="font-mono text-xs text-slate-500">{doc.patientMrn}</div>
                  </td>
                  <td className="py-3.5 pr-4 text-slate-600">
                    {doc.documentType} · {doc.fileSizeKb} KB
                  </td>
                  <td className="py-3.5 pr-4 font-mono text-xs text-slate-500">
                    {doc.storageKey}
                  </td>
                  <td className="py-3.5 pr-4">
                    <Badge variant={statusVariant(doc.processingStatus)}>
                      {doc.processingStatus}
                    </Badge>
                  </td>
                  <td className="py-3.5 text-xs text-slate-500">{doc.uploadedAt}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  );
}
