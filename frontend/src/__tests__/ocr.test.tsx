import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { OcrReviewPanel } from "@/components/records/OcrReviewPanel";
import { resetClientAuthState } from "@/lib/api";
import type {
  DocumentProcessingJob,
  ExtractedLabCandidate,
  MedicalDocumentRecord,
} from "@/types/labsense";

afterEach(() => {
  vi.unstubAllGlobals();
  resetClientAuthState();
  document.cookie = "labsense_csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
});

const DOC_ID = "99999999-9999-4999-8999-999999999999";
const ORG_ID = "22222222-2222-2222-2222-222222222222";
const PATIENT_ID = "44444444-4444-4444-8444-444444444444";

const SAMPLE_DOC: MedicalDocumentRecord = {
  id: DOC_ID,
  patient_id: PATIENT_ID,
  organization_id: ORG_ID,
  uploaded_by_user_id: "55555555-5555-5555-5555-555555555555",
  document_category: "laboratory_report",
  document_type: "lab_report",
  original_filename: "cbc_ocr_test.pdf",
  mime_type: "application/pdf",
  file_size_bytes: 4096,
  sha256_checksum: "b".repeat(64),
  description: null,
  document_date: "2026-12-01",
  document_status: "active",
  created_at: "2026-12-07T10:00:00Z",
  updated_at: "2026-12-07T10:00:00Z",
  archived_at: null,
};

const COMPLETED_JOB: DocumentProcessingJob = {
  id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  document_id: DOC_ID,
  organization_id: ORG_ID,
  patient_id: PATIENT_ID,
  status: "completed",
  processing_stage: "completed",
  extraction_method: "pymupdf_text",
  page_count: 1,
  extracted_text: "Hemoglobin: 13.5 g/dL\nWBC Count: 7500 cells/cumm",
  extracted_pages: [
    { page_number: 1, method: "embedded_text", text: "Hemoglobin: 13.5 g/dL\nWBC Count: 7500" },
  ],
  error_code: null,
  error_message_safe: null,
  retry_count: 0,
  created_at: "2026-12-07T10:01:00Z",
  started_at: "2026-12-07T10:01:01Z",
  completed_at: "2026-12-07T10:01:02Z",
};

const CAND_1: ExtractedLabCandidate = {
  id: "cccccccc-1111-4111-8111-cccccccccccc",
  processing_job_id: COMPLETED_JOB.id,
  document_id: DOC_ID,
  organization_id: ORG_ID,
  patient_id: PATIENT_ID,
  test_name_original: "Hemoglobin",
  normalized_test_name: "Hemoglobin",
  result_value_original: "13.5",
  is_numeric: true,
  numeric_value: "13.5",
  unit_original: "g/dL",
  reference_range_original: "13.0 - 17.0",
  printed_flag: null,
  specimen: "Whole Blood",
  collection_date: "2026-12-01",
  page_number: 1,
  source_text: "Hemoglobin: 13.5 g/dL",
  ocr_confidence: null,
  parser_confidence: "0.95",
  extraction_confidence: "0.95",
  needs_review: false,
  review_notes: null,
  review_status: "pending",
  reviewed_by_user_id: null,
  reviewed_at: null,
  rejection_reason: null,
  confirmed_test_result_id: null,
  created_at: "2026-12-07T10:01:02Z",
  updated_at: "2026-12-07T10:01:02Z",
};

const CAND_LOW_CONF: ExtractedLabCandidate = {
  ...CAND_1,
  id: "cccccccc-2222-4222-8222-cccccccccccc",
  test_name_original: "WBC Count",
  normalized_test_name: null,
  result_value_original: "7500",
  unit_original: null,
  reference_range_original: null,
  ocr_confidence: "0.62",
  parser_confidence: "0.72",
  extraction_confidence: "0.62",
  needs_review: true,
  review_notes: "low_ocr_confidence, missing_unit",
  source_text: "WBC Count: 7500",
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function stubAuthRefreshAndCustom(
  handler: (url: string, init?: RequestInit) => Response | Promise<Response>,
) {
  document.cookie = "labsense_csrf_token=csrf-ocr-test";
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/auth/refresh")) {
        return jsonResponse({
          access_token: "token-ocr-doc",
          token_type: "bearer",
          expires_in: 900,
          csrf_token: "csrf-ocr-test",
          user: {
            id: "55555555-5555-5555-5555-555555555555",
            email: "ocr.doc@example.org",
            full_name: "Dr. OCR",
            role: "doctor",
            is_active: true,
            created_at: "2026-12-07T10:00:00Z",
            last_login_at: "2026-12-07T10:00:00Z",
          },
        });
      }
      return handler(url, init);
    }),
  );
}

describe("OCR laboratory extraction and human review UI", () => {
  it("queues OCR extraction, polls until completed, and renders extracted candidates", async () => {
    let processRequested = false;
    let statusPollCount = 0;

    stubAuthRefreshAndCustom((url, init) => {
      if (url.includes(`/api/v1/documents/${DOC_ID}/extracted-results`)) {
        return jsonResponse({
          document_id: DOC_ID,
          processing_job: processRequested ? COMPLETED_JOB : null,
          items: processRequested ? [CAND_1, CAND_LOW_CONF] : [],
          confirmed_results: [],
          total: processRequested ? 2 : 0,
          offset: 0,
          limit: 50,
        });
      }
      if (url.endsWith(`/api/v1/documents/${DOC_ID}/process`) && init?.method === "POST") {
        processRequested = true;
        return jsonResponse(
          { ...COMPLETED_JOB, status: "queued", processing_stage: "queued" },
          202,
        );
      }
      if (url.endsWith(`/api/v1/documents/${DOC_ID}/processing`)) {
        statusPollCount += 1;
        return jsonResponse(COMPLETED_JOB);
      }
      return jsonResponse({ error: { code: "unexpected", message: "Unexpected URL" } }, 404);
    });

    render(<OcrReviewPanel document={SAMPLE_DOC} organizationId={ORG_ID} canReview={true} />);

    const runBtn = await screen.findByRole("button", { name: "Run OCR Extraction" });
    fireEvent.click(runBtn);

    expect(
      await screen.findByText(/OCR extraction queued in background/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Processing..." })).toBeDisabled();

    await waitFor(
      () => {
        expect(statusPollCount).toBeGreaterThanOrEqual(1);
        expect(screen.getByText("Hemoglobin")).toBeInTheDocument();
      },
      { timeout: 4000 },
    );
  });

  it("displays confidence badges, supports inline edit, prevents premature confirmation, and confirms approval/rejection", async () => {
    let approveCalls = 0;
    stubAuthRefreshAndCustom((url, init) => {
      if (url.includes(`/api/v1/documents/${DOC_ID}/extracted-results`)) {
        return jsonResponse({
          document_id: DOC_ID,
          processing_job: COMPLETED_JOB,
          items: [CAND_1, CAND_LOW_CONF],
          confirmed_results: [],
          total: 2,
          offset: 0,
          limit: 50,
        });
      }
      if (url.endsWith(`/api/v1/extracted-results/${CAND_1.id}`) && init?.method === "PUT") {
        const body = JSON.parse(String(init.body));
        return jsonResponse({
          ...CAND_1,
          ...body,
          review_status: "edited",
          needs_review: false,
        });
      }
      if (
        url.endsWith(`/api/v1/extracted-results/${CAND_1.id}/approve`) &&
        init?.method === "POST"
      ) {
        approveCalls += 1;
        return jsonResponse({
          candidate: {
            ...CAND_1,
            result_value_original: "13.9",
            review_status: "approved",
            confirmed_test_result_id: "dddddddd-1111-4111-8111-dddddddddddd",
          },
          confirmed_result: {
            id: "dddddddd-1111-4111-8111-dddddddddddd",
            report_id: "eeeeeeee-1111-4111-8111-eeeeeeeeeeee",
            parameter_id: null,
            source_candidate_id: CAND_1.id,
            raw_parameter_name: "Hemoglobin",
            numeric_value: "13.9",
            text_value: null,
            unit: "g/dL",
            reference_low: "13.0",
            reference_high: "17.0",
            reference_range_text: "13.0 - 17.0",
            printed_flag: null,
            page_number: 1,
            extraction_confidence: "0.95",
            is_verified: true,
            approved_by_user_id: "55555555-5555-5555-5555-555555555555",
            approved_at: "2026-12-07T10:05:00Z",
          },
        });
      }
      if (
        url.endsWith(`/api/v1/extracted-results/${CAND_LOW_CONF.id}/reject`) &&
        init?.method === "POST"
      ) {
        return jsonResponse({
          ...CAND_LOW_CONF,
          review_status: "rejected",
          needs_review: false,
          rejection_reason: "Illegible scan",
        });
      }
      return jsonResponse({ error: { code: "unexpected", message: "Unexpected URL" } }, 404);
    });

    render(<OcrReviewPanel document={SAMPLE_DOC} organizationId={ORG_ID} canReview={true} />);

    expect(await screen.findByText("Hemoglobin")).toBeInTheDocument();
    expect(screen.getByText("Embedded PDF")).toBeInTheDocument();
    expect(screen.getByText("95%")).toBeInTheDocument();
    expect(screen.getByText("62%")).toBeInTheDocument();
    expect(screen.getByText("72%")).toBeInTheDocument();
    expect(screen.getByText("Needs Review")).toBeInTheDocument();

    // Toggle extracted OCR text
    fireEvent.click(screen.getByRole("button", { name: "View Extracted OCR Text" }));
    expect(await screen.findByText(/Page 1 \(embedded_text\)/)).toBeInTheDocument();

    // Edit first candidate
    const editButtons = screen.getAllByRole("button", { name: "Edit" });
    fireEvent.click(editButtons[0]!);
    fireEvent.change(screen.getByLabelText("Edit result value"), { target: { value: "13.9" } });
    fireEvent.click(screen.getByRole("button", { name: "Save Edits" }));

    expect(await screen.findByText("Human-Reviewed Draft")).toBeInTheDocument();
    expect(screen.getByText("Confirmed Laboratory Results (0)")).toBeInTheDocument();

    // Explicit approve confirmation flow
    const approveButtons = screen.getAllByRole("button", { name: "Approve" });
    fireEvent.click(approveButtons[0]!);
    fireEvent.click(screen.getByRole("button", { name: "Confirm Approve" }));

    expect(await screen.findByText("Confirmed Laboratory Results (1)")).toBeInTheDocument();
    expect(screen.getByText("Verified TestResult")).toBeInTheDocument();
    expect(approveCalls).toBe(1);

    // Reject second candidate
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    fireEvent.change(screen.getByLabelText("Rejection reason"), {
      target: { value: "Illegible scan" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm Reject" }));

    await waitFor(() => {
      expect(screen.getByText("Reason: Illegible scan")).toBeInTheDocument();
    });
  });

  it("displays failed OCR error state safely and does not mark failed approvals as confirmed", async () => {
    const failedJob: DocumentProcessingJob = {
      ...COMPLETED_JOB,
      status: "failed",
      processing_stage: "failed",
      extracted_text: null,
      extracted_pages: [],
      error_code: "malformed_pdf",
      error_message_safe: "PDF document is corrupted or could not be parsed safely.",
    };

    stubAuthRefreshAndCustom((url, init) => {
      if (url.includes(`/api/v1/documents/${DOC_ID}/extracted-results`)) {
        return jsonResponse({
          document_id: DOC_ID,
          processing_job: failedJob,
          items: [CAND_1],
          confirmed_results: [],
          total: 1,
          offset: 0,
          limit: 50,
        });
      }
      if (
        url.endsWith(`/api/v1/extracted-results/${CAND_1.id}/approve`) &&
        init?.method === "POST"
      ) {
        return jsonResponse(
          { error: { code: "consent_required", message: "Consent revoked" } },
          403,
        );
      }
      return jsonResponse({ error: { code: "unexpected", message: "Unexpected URL" } }, 404);
    });

    render(<OcrReviewPanel document={SAMPLE_DOC} organizationId={ORG_ID} canReview={true} />);

    expect(
      await screen.findByText(/Processing failed \(malformed_pdf\):/i),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry OCR Extraction" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm Approve" }));

    expect(await screen.findByText("Consent revoked")).toBeInTheDocument();
    expect(screen.getByText("Confirmed Laboratory Results (0)")).toBeInTheDocument();
  });

  it("restricts ORG_ADMIN from editing/approving clinical values while allowing OCR trigger", async () => {
    stubAuthRefreshAndCustom((url) => {
      if (url.includes(`/api/v1/documents/${DOC_ID}/extracted-results`)) {
        return jsonResponse({
          document_id: DOC_ID,
          processing_job: COMPLETED_JOB,
          items: [CAND_1],
          confirmed_results: [],
          total: 1,
          offset: 0,
          limit: 50,
        });
      }
      return jsonResponse({ error: { code: "unexpected", message: "Unexpected URL" } }, 404);
    });

    render(
      <OcrReviewPanel
        document={SAMPLE_DOC}
        organizationId={ORG_ID}
        canTriggerOcr={true}
        canReview={false}
      />,
    );

    expect(await screen.findByText("Hemoglobin")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reprocess Document" })).toBeInTheDocument();
    expect(
      screen.getByText(/Organization administrators may trigger OCR extraction/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
  });
});
