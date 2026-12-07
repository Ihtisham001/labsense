import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import RecordsPage from "@/app/records/page";
import { TenantProvider } from "@/components/providers/TenantContext";
import { validateDocumentFileForClient } from "@/components/records/DocumentUploadCard";
import { resetClientAuthState } from "@/lib/api";

let mockSearchParams = "";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/records",
  useSearchParams: () => new URLSearchParams(mockSearchParams),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  mockSearchParams = "";
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const SYNTHETIC_DOCTOR_USER = {
  id: "55555555-5555-5555-5555-555555555555",
  email: "synth.doctor@example.org",
  full_name: "Dr. Synthetic",
  role: "doctor",
  is_active: true,
  created_at: "2026-12-07T10:00:00Z",
  last_login_at: "2026-12-07T10:00:00Z",
};

const SYNTHETIC_PATIENT_USER = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "synth.patient@example.org",
  full_name: "Synthetic Patient",
  role: "patient",
  is_active: true,
  created_at: "2026-12-07T10:00:00Z",
  last_login_at: "2026-12-07T10:00:00Z",
};

const SYNTHETIC_ORG_ID = "22222222-2222-2222-2222-222222222222";

const SYNTHETIC_ORGS = [
  {
    id: SYNTHETIC_ORG_ID,
    name: "Synthetic Alpha Diagnostics",
    organization_type: "diagnostic_lab",
    registration_identifier: "SYN-001",
    status: "active",
    created_at: "2026-12-07T10:00:00Z",
    updated_at: "2026-12-07T10:00:00Z",
    membership_role: "doctor",
    membership_status: "active",
  },
];

const SYNTHETIC_DOC_ID = "77777777-7777-4777-8777-777777777777";
const SYNTHETIC_PATIENT_ID = "44444444-4444-4444-8444-444444444444";

const SAMPLE_DOC = {
  id: SYNTHETIC_DOC_ID,
  patient_id: SYNTHETIC_PATIENT_ID,
  organization_id: SYNTHETIC_ORG_ID,
  uploaded_by_user_id: SYNTHETIC_DOCTOR_USER.id,
  document_category: "laboratory_report",
  document_type: "lab_report",
  original_filename: "cbc_synthetic_panel.pdf",
  mime_type: "application/pdf",
  file_size_bytes: 2048,
  sha256_checksum: "a".repeat(64),
  description: "Synthetic CBC baseline PDF",
  document_date: "2026-12-01",
  document_status: "active",
  created_at: "2026-12-07T10:15:00Z",
  updated_at: "2026-12-07T10:15:00Z",
  archived_at: null,
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("Medical documents frontend workflow", () => {
  it("validates file types and sizes client-side before upload", () => {
    const emptyFile = new File([], "empty.pdf", { type: "application/pdf" });
    expect(validateDocumentFileForClient(emptyFile)).toContain("Empty files");

    const exeFile = new File([new Uint8Array([0x4d, 0x5a])], "evil.exe", {
      type: "application/octet-stream",
    });
    expect(validateDocumentFileForClient(exeFile)).toContain("Unsupported file format");

    const oversizedFile = new File([new Uint8Array(1024)], "huge.pdf", {
      type: "application/pdf",
    });
    Object.defineProperty(oversizedFile, "size", { value: 11 * 1024 * 1024 });
    expect(validateDocumentFileForClient(oversizedFile)).toContain("10 MB");

    const validPdf = new File(["%PDF-1.4\n%ok"], "panel.pdf", { type: "application/pdf" });
    expect(validateDocumentFileForClient(validPdf)).toBeNull();
  });

  it("loads patient self-service documents, inspects detail, and supports archival", async () => {
    document.cookie = "labsense_csrf_token=csrf-doc-test";
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/refresh")) {
        return jsonResponse({
          access_token: "token-patient-1",
          token_type: "bearer",
          expires_in: 900,
          csrf_token: "csrf-doc-test",
          user: SYNTHETIC_PATIENT_USER,
        });
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse(SYNTHETIC_PATIENT_USER);
      }
      if (url.endsWith("/api/v1/organizations")) {
        return jsonResponse([]);
      }
      if (url.includes("/api/v1/patients/me/documents")) {
        return jsonResponse({ items: [SAMPLE_DOC], total: 1 });
      }
      if (url.endsWith(`/api/v1/documents/${SYNTHETIC_DOC_ID}`) && init?.method === "DELETE") {
        return jsonResponse({
          id: SYNTHETIC_DOC_ID,
          patient_id: SYNTHETIC_PATIENT_ID,
          organization_id: SYNTHETIC_ORG_ID,
          document_status: "archived",
          archived_at: "2026-12-07T11:00:00Z",
          archived_by_user_id: SYNTHETIC_PATIENT_USER.id,
          archive_reason: "No longer needed",
        });
      }
      return jsonResponse({ error: { code: "unexpected", message: "Unexpected URL" } }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <TenantProvider>
        <RecordsPage />
      </TenantProvider>,
    );

    expect(await screen.findByText("cbc_synthetic_panel.pdf")).toBeInTheDocument();
    expect(screen.getByText("Synthetic Demonstration Metadata")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "cbc_synthetic_panel.pdf" }));
    expect(await screen.findByText(`Document Detail: cbc_synthetic_panel.pdf`)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Archive Document (Soft-Delete)"), {
      target: { value: "No longer needed" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Archive Document" }));

    await waitFor(() => {
      expect(screen.getByText(/Archived "cbc_synthetic_panel.pdf"/)).toBeInTheDocument();
    });
  });

  it("allows clinical org staff to load consented patient records and upload a document", async () => {
    document.cookie = "labsense_csrf_token=csrf-doc-test";
    mockSearchParams = `patientId=${SYNTHETIC_PATIENT_ID}`;

    const uploadedDoc = {
      ...SAMPLE_DOC,
      id: "88888888-8888-4888-8888-888888888888",
      original_filename: "new_blood_report.pdf",
      document_category: "blood_test_report",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/refresh")) {
        return jsonResponse({
          access_token: "token-doc-1",
          token_type: "bearer",
          expires_in: 900,
          csrf_token: "csrf-doc-test",
          user: SYNTHETIC_DOCTOR_USER,
        });
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse(SYNTHETIC_DOCTOR_USER);
      }
      if (url.endsWith("/api/v1/organizations")) {
        return jsonResponse(SYNTHETIC_ORGS);
      }
      if (
        url.includes(
          `/api/v1/organizations/${SYNTHETIC_ORG_ID}/patients/${SYNTHETIC_PATIENT_ID}/documents`,
        )
      ) {
        return jsonResponse({ items: [SAMPLE_DOC], total: 1 });
      }
      return jsonResponse({ error: { code: "unexpected", message: "Unexpected URL" } }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    class MockXMLHttpRequest {
      status = 201;
      responseText = JSON.stringify(uploadedDoc);
      withCredentials = false;
      upload: { onprogress?: ((ev: ProgressEvent) => void) | null } = {};
      onload: (() => void) | null = null;
      onerror: (() => void) | null = null;
      open() {}
      setRequestHeader() {}
      send() {
        this.upload.onprogress?.({
          lengthComputable: true,
          loaded: 100,
          total: 100,
        } as ProgressEvent);
        this.onload?.();
      }
      abort() {}
    }
    vi.stubGlobal("XMLHttpRequest", MockXMLHttpRequest);

    const { container } = render(
      <TenantProvider>
        <RecordsPage />
      </TenantProvider>,
    );

    expect(await screen.findByText(/Organization Context: Synthetic Alpha Diagnostics/)).toBeInTheDocument();
    expect(await screen.findByText("cbc_synthetic_panel.pdf")).toBeInTheDocument();

    const fileInput = container.querySelector("#document-file-input") as HTMLInputElement;
    const validFile = new File(["%PDF-1.4\n%test"], "new_blood_report.pdf", {
      type: "application/pdf",
    });
    fireEvent.change(fileInput, { target: { files: [validFile] } });

    fireEvent.change(screen.getByLabelText("Document Category"), {
      target: { value: "blood_test_report" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Upload Document" }));

    expect(await screen.findByText(/Uploaded "new_blood_report.pdf" securely\./)).toBeInTheDocument();
    expect(await screen.findByText("new_blood_report.pdf")).toBeInTheDocument();
  });

  it("renders PDF preview in a restrictive sandbox iframe and revokes temporary object URLs", async () => {
    document.cookie = "labsense_csrf_token=csrf-doc-test";
    const originalCreateObjectURL = URL.createObjectURL;
    const originalRevokeObjectURL = URL.revokeObjectURL;
    const createObjectUrlSpy = vi.fn(() => "blob:http://localhost:3000/mock-pdf-preview");
    const revokeObjectUrlSpy = vi.fn();
    URL.createObjectURL = createObjectUrlSpy;
    URL.revokeObjectURL = revokeObjectUrlSpy;

    try {
      const requestedUrls: string[] = [];
      const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : input.toString();
        requestedUrls.push(url);
        if (url.endsWith("/api/v1/auth/refresh")) {
          return jsonResponse({
            access_token: "token-patient-preview",
            token_type: "bearer",
            expires_in: 900,
            csrf_token: "csrf-doc-test",
            user: SYNTHETIC_PATIENT_USER,
          });
        }
        if (url.endsWith("/api/v1/auth/me")) {
          return jsonResponse(SYNTHETIC_PATIENT_USER);
        }
        if (url.endsWith("/api/v1/organizations")) {
          return jsonResponse([]);
        }
        if (url.includes("/api/v1/patients/me/documents")) {
          return jsonResponse({ items: [SAMPLE_DOC], total: 1 });
        }
        if (url.endsWith(`/api/v1/documents/${SYNTHETIC_DOC_ID}/preview`)) {
          return new Response(new Blob(["%PDF-1.4"], { type: "application/pdf" }), {
            status: 200,
            headers: {
              "Content-Type": "application/pdf",
              "Content-Disposition": 'inline; filename="cbc_synthetic_panel.pdf"',
            },
          });
        }
        return jsonResponse({ error: { code: "unexpected", message: "Unexpected URL" } }, 404);
      });
      vi.stubGlobal("fetch", fetchMock);

      const { unmount } = render(
        <TenantProvider>
          <RecordsPage />
        </TenantProvider>,
      );

      expect(await screen.findByText("cbc_synthetic_panel.pdf")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Preview" }));

      const iframe = await screen.findByTitle("Sandboxed preview of cbc_synthetic_panel.pdf");
      expect(iframe).toHaveAttribute("sandbox", "");
      expect(iframe).toHaveAttribute("referrerPolicy", "no-referrer");
      expect(requestedUrls.some((u) => u.endsWith(`/documents/${SYNTHETIC_DOC_ID}/preview`))).toBe(
        true,
      );
      expect(
        requestedUrls.some((u) => u.endsWith(`/documents/${SYNTHETIC_DOC_ID}/download`)),
      ).toBe(false);

      // Closing preview revokes temporary object URL immediately.
      fireEvent.click(screen.getByRole("button", { name: "Close Preview" }));
      expect(revokeObjectUrlSpy).toHaveBeenCalledWith("blob:http://localhost:3000/mock-pdf-preview");

      // Re-open preview and verify unmount also revokes temporary object URL.
      fireEvent.click(screen.getByRole("button", { name: "Preview" }));
      await screen.findByTitle("Sandboxed preview of cbc_synthetic_panel.pdf");
      unmount();
      expect(revokeObjectUrlSpy).toHaveBeenCalledTimes(2);
    } finally {
      URL.createObjectURL = originalCreateObjectURL;
      URL.revokeObjectURL = originalRevokeObjectURL;
    }
  });

  it("blocks unsafe MIME types during preview and handles unauthorized preview attempts", async () => {
    document.cookie = "labsense_csrf_token=csrf-doc-test";
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/refresh")) {
        return jsonResponse({
          access_token: "token-patient-unsafe",
          token_type: "bearer",
          expires_in: 900,
          csrf_token: "csrf-doc-test",
          user: SYNTHETIC_PATIENT_USER,
        });
      }
      if (url.endsWith("/api/v1/auth/me")) {
        return jsonResponse(SYNTHETIC_PATIENT_USER);
      }
      if (url.endsWith("/api/v1/organizations")) {
        return jsonResponse([]);
      }
      if (url.includes("/api/v1/patients/me/documents")) {
        return jsonResponse({ items: [SAMPLE_DOC], total: 1 });
      }
      if (url.endsWith(`/api/v1/documents/${SYNTHETIC_DOC_ID}/preview`)) {
        return new Response("<svg onload=alert(1)></svg>", {
          status: 200,
          headers: { "Content-Type": "image/svg+xml" },
        });
      }
      return jsonResponse({ error: { code: "unexpected", message: "Unexpected URL" } }, 404);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <TenantProvider>
        <RecordsPage />
      </TenantProvider>,
    );

    expect(await screen.findByText("cbc_synthetic_panel.pdf")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    expect(
      await screen.findByText(/Unsupported media type returned for sandboxed preview/i),
    ).toBeInTheDocument();
    expect(screen.queryByTitle(/Sandboxed preview/)).not.toBeInTheDocument();
  });
});
