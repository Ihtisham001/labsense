"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useTenantContext } from "@/components/providers/TenantContext";
import { DocumentUploadCard } from "@/components/records/DocumentUploadCard";
import { OcrReviewPanel } from "@/components/records/OcrReviewPanel";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { SyntheticNotice } from "@/components/ui/SyntheticNotice";
import { DEMO_DOCUMENTS } from "@/features/demo-data/syntheticData";
import {
  ApiRequestError,
  archiveMedicalDocument,
  downloadDocumentBlob,
  listMyPatientDocuments,
  listPatientDocuments,
  previewDocumentBlob,
} from "@/lib/api";
import {
  DOCUMENT_CATEGORY_LABELS,
  type DocumentCategory,
  type MedicalDocumentRecord,
} from "@/types/labsense";

const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function formatFileSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function RecordsPageContent() {
  const { user, activeOrganization, isLoading: isAuthLoading } = useTenantContext();
  const searchParams = useSearchParams();
  const rawQueryPatient = searchParams.get("patientId")?.trim() ?? "";
  const initialQueryPatient = UUID_PATTERN.test(rawQueryPatient) ? rawQueryPatient : "";

  const [patientIdInput, setPatientIdInput] = useState(initialQueryPatient);
  const [loadedPatientId, setLoadedPatientId] = useState(initialQueryPatient);
  const [categoryFilter, setCategoryFilter] = useState<DocumentCategory | "">("");
  const [includeArchived, setIncludeArchived] = useState(false);

  const [documents, setDocuments] = useState<MedicalDocumentRecord[]>([]);
  const [isLoadingDocs, setIsLoadingDocs] = useState(false);
  const [docsError, setDocsError] = useState<string | null>(null);

  const [selectedDoc, setSelectedDoc] = useState<MedicalDocumentRecord | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const previewUrlRef = useRef<string | null>(null);
  const [previewMimeType, setPreviewMimeType] = useState<string | null>(null);
  const [isPreviewLoading, setIsPreviewLoading] = useState(false);
  const [isDownloadingId, setIsDownloadingId] = useState<string | null>(null);
  const [isArchivingId, setIsArchivingId] = useState<string | null>(null);
  const [archiveReason, setArchiveReason] = useState("");
  const [actionFeedback, setActionFeedback] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const orgRole = activeOrganization?.membership_role ?? null;
  const hasClinicalOrgAccess =
    Boolean(activeOrganization) &&
    (orgRole === "org_admin" || orgRole === "doctor" || orgRole === "laboratory_staff");
  const isViewerOnlyOrg = Boolean(activeOrganization) && orgRole === "viewer";

  const revokePreview = useCallback(() => {
    if (previewUrlRef.current) {
      URL.revokeObjectURL(previewUrlRef.current);
      previewUrlRef.current = null;
    }
    setPreviewUrl(null);
    setPreviewMimeType(null);
  }, []);

  useEffect(() => {
    return () => {
      if (previewUrlRef.current) {
        URL.revokeObjectURL(previewUrlRef.current);
        previewUrlRef.current = null;
      }
    };
  }, []);

  // Load patient-owned documents automatically when authenticated as a patient without org mode.
  useEffect(() => {
    if (!user || hasClinicalOrgAccess || isViewerOnlyOrg) {
      return;
    }
    const controller = new AbortController();
    async function loadSelfDocuments() {
      setIsLoadingDocs(true);
      setDocsError(null);
      try {
        const result = await listMyPatientDocuments(
          { category: categoryFilter, includeArchived },
          controller.signal,
        );
        setDocuments(result.items);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setDocsError(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to load your medical documents.",
        );
      } finally {
        setIsLoadingDocs(false);
      }
    }
    void loadSelfDocuments();
    return () => controller.abort();
  }, [user, hasClinicalOrgAccess, isViewerOnlyOrg, categoryFilter, includeArchived]);

  // Load organization-scoped patient documents whenever loadedPatientId or filters change.
  useEffect(() => {
    if (!user || !hasClinicalOrgAccess || !activeOrganization || !loadedPatientId) {
      return;
    }
    const controller = new AbortController();
    async function loadOrgPatientDocuments() {
      if (!activeOrganization) {
        return;
      }
      setIsLoadingDocs(true);
      setDocsError(null);
      try {
        const result = await listPatientDocuments(
          activeOrganization.id,
          loadedPatientId,
          { category: categoryFilter, includeArchived },
          controller.signal,
        );
        setDocuments(result.items);
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setDocuments([]);
        setDocsError(
          err instanceof ApiRequestError
            ? err.message
            : "Unable to retrieve patient documents for this organization.",
        );
      } finally {
        setIsLoadingDocs(false);
      }
    }
    void loadOrgPatientDocuments();
    return () => {
      controller.abort();
    };
  }, [user, hasClinicalOrgAccess, activeOrganization, loadedPatientId, categoryFilter, includeArchived]);

  // Clear previously loaded patient documents, previews, and selection across logout/org/role changes.
  useEffect(() => {
    if (isAuthLoading) {
      return;
    }
    let active = true;
    Promise.resolve().then(() => {
      if (!active) return;
      if (!user || isViewerOnlyOrg) {
        setDocuments([]);
        setSelectedDoc(null);
        setLoadedPatientId("");
        revokePreview();
      }
    });
    return () => {
      active = false;
    };
  }, [isAuthLoading, user, isViewerOnlyOrg, activeOrganization?.id, revokePreview]);

  const handleLoadPatientDocuments = () => {
    const trimmed = patientIdInput.trim();
    setActionFeedback(null);
    setActionError(null);
    revokePreview();
    setSelectedDoc(null);
    if (!UUID_PATTERN.test(trimmed)) {
      setDocsError("Enter a valid Patient UUID to load consented medical documents.");
      return;
    }
    setDocsError(null);
    setLoadedPatientId(trimmed);
  };

  const handleUploadedDocument = (created: MedicalDocumentRecord) => {
    setDocuments((prev) => [created, ...prev.filter((item) => item.id !== created.id)]);
    setSelectedDoc(created);
    revokePreview();
    setActionError(null);
    setActionFeedback(`Stored "${created.original_filename}" securely in private storage.`);
  };

  const handleSelectDocument = (doc: MedicalDocumentRecord) => {
    if (selectedDoc?.id !== doc.id) {
      revokePreview();
    }
    setSelectedDoc(doc);
    setActionError(null);
    setActionFeedback(null);
  };

  const handleDownload = async (doc: MedicalDocumentRecord) => {
    setIsDownloadingId(doc.id);
    setActionError(null);
    try {
      const { blob, filename } = await downloadDocumentBlob(
        doc.id,
        hasClinicalOrgAccess ? activeOrganization?.id : null,
      );
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = filename || doc.original_filename;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      setActionFeedback(`Downloaded "${doc.original_filename}".`);
    } catch (err) {
      setActionError(
        err instanceof ApiRequestError ? err.message : "Failed to download medical document.",
      );
    } finally {
      setIsDownloadingId(null);
    }
  };

  const handlePreview = async (doc: MedicalDocumentRecord) => {
    setIsPreviewLoading(true);
    setActionError(null);
    revokePreview();
    try {
      const { blob, mimeType } = await previewDocumentBlob(
        doc.id,
        hasClinicalOrgAccess ? activeOrganization?.id : null,
      );
      if (mimeType !== "application/pdf" && mimeType !== "image/jpeg" && mimeType !== "image/png") {
        throw new ApiRequestError(
          "Preview refused: only sanitized PDF, JPEG, and PNG files may be rendered.",
          { status: 415, code: "unsafe_preview_mime_type" },
        );
      }
      const objectUrl = URL.createObjectURL(blob);
      if (previewUrlRef.current) {
        URL.revokeObjectURL(previewUrlRef.current);
      }
      previewUrlRef.current = objectUrl;
      setSelectedDoc(doc);
      setPreviewUrl(objectUrl);
      setPreviewMimeType(mimeType);
    } catch (err) {
      setActionError(
        err instanceof ApiRequestError ? err.message : "Failed to load secure document preview.",
      );
    } finally {
      setIsPreviewLoading(false);
    }
  };

  const handleArchive = async (doc: MedicalDocumentRecord) => {
    setIsArchivingId(doc.id);
    setActionError(null);
    setActionFeedback(null);
    try {
      const archived = await archiveMedicalDocument(doc.id, {
        archiveReason: archiveReason.trim() || undefined,
        organizationId: hasClinicalOrgAccess ? activeOrganization?.id : null,
      });
      setArchiveReason("");
      revokePreview();
      setDocuments((prev) =>
        includeArchived
          ? prev.map((item) =>
              item.id === doc.id
                ? {
                    ...item,
                    document_status: archived.document_status,
                    archived_at: archived.archived_at,
                  }
                : item,
            )
          : prev.filter((item) => item.id !== doc.id),
      );
      if (selectedDoc?.id === doc.id) {
        setSelectedDoc(
          includeArchived
            ? {
                ...doc,
                document_status: archived.document_status,
                archived_at: archived.archived_at,
              }
            : null,
        );
      }
      setActionFeedback(
        `Archived "${doc.original_filename}" (audit history preserved).`,
      );
    } catch (err) {
      setActionError(
        err instanceof ApiRequestError ? err.message : "Unable to archive document.",
      );
    } finally {
      setIsArchivingId(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="rounded-lg border border-slate-200 bg-white px-5 py-4 shadow-sm">
        <h2 className="text-base font-semibold text-slate-900">
          Secure Medical Document Repository
        </h2>
        <p className="mt-1 text-xs text-slate-600">
          Milestone 03B — Tenant-isolated, consent-verified ingestion and streaming retrieval for
          PDF, JPEG, and PNG clinical files. Document bytes live in private storage with randomized
          internal keys and SHA-256 verification.
        </p>
      </div>

      {isAuthLoading ? (
        <Card className="p-5">
          <h3 className="text-sm font-semibold text-slate-900">Loading Session</h3>
          <p className="mt-1 text-sm text-slate-600">Checking authenticated session...</p>
        </Card>
      ) : !user ? (
        <Card className="p-5">
          <h3 className="text-sm font-semibold text-slate-900">Authentication Required</h3>
          <p className="mt-0.5 text-xs text-slate-500">
            Sign in with a patient or authorized organization clinician account to upload or retrieve
            clinical documents.
          </p>
          <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
            <p className="text-xs text-slate-600">
              All medical document endpoints enforce active session validation, organization tenant
              boundaries, patient linkage, and explicit consent.
            </p>
            <Link
              href="/login"
              className="rounded-md bg-teal-700 px-4 py-2 text-xs font-semibold text-white hover:bg-teal-800"
            >
              Sign in to LabSense
            </Link>
          </div>
        </Card>
      ) : (
        <div className="space-y-6">
          {isViewerOnlyOrg && activeOrganization ? (
            <div className="rounded-md border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900">
              Your membership in <strong>{activeOrganization.name}</strong> has the{" "}
              <code>viewer</code> role. Uploading, downloading, or managing patient clinical
              documents requires an <code>org_admin</code>, <code>doctor</code>, or{" "}
              <code>laboratory_staff</code> membership.
            </div>
          ) : null}

          {hasClinicalOrgAccess && activeOrganization ? (
            <div className="space-y-6">
              <Card className="p-5">
                <div className="mb-3">
                  <h3 className="text-sm font-semibold text-slate-900">
                    Organization Context: {activeOrganization.name}
                  </h3>
                  <p className="mt-0.5 text-xs text-slate-500">
                    Role: {activeOrganization.membership_role} · Select a consented patient to
                    upload or review documents
                  </p>
                </div>
                <div className="grid gap-3 md:grid-cols-[1fr_auto_auto]">
                  <div>
                    <label
                      htmlFor="target-patient-id-input"
                      className="block text-xs font-medium text-slate-700"
                    >
                      Consented Patient UUID
                    </label>
                    <input
                      id="target-patient-id-input"
                      type="text"
                      value={patientIdInput}
                      onChange={(event) => setPatientIdInput(event.target.value)}
                      placeholder="e.g. 550e8400-e29b-41d4-a716-446655440000"
                      className="mt-1 w-full rounded-md border border-slate-300 px-3 py-2 font-mono text-xs text-slate-900 focus:border-teal-600 focus:outline-none"
                    />
                  </div>
                  <div className="flex items-end">
                    <button
                      type="button"
                      onClick={handleLoadPatientDocuments}
                      className="rounded-md bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800"
                    >
                      Load Patient Documents
                    </button>
                  </div>
                </div>
              </Card>

              <DocumentUploadCard
                organizationId={activeOrganization.id}
                organizationName={activeOrganization.name}
                patientId={
                  UUID_PATTERN.test(patientIdInput.trim())
                    ? patientIdInput.trim()
                    : loadedPatientId
                }
                onUploaded={handleUploadedDocument}
              />
            </div>
          ) : null}

          {!isViewerOnlyOrg ? (
            <Card className="p-5">
              <div className="mb-4">
                <h3 className="text-sm font-semibold text-slate-900">
                  {hasClinicalOrgAccess
                    ? "Organization Patient Documents"
                    : "My Stored Medical Documents"}
                </h3>
                <p className="mt-0.5 text-xs text-slate-500">
                  {hasClinicalOrgAccess
                    ? loadedPatientId
                      ? `Scoped to patient ${loadedPatientId} inside ${activeOrganization?.name}`
                      : "Enter a Patient UUID and click Load Patient Documents"
                    : "Authorized documents linked to your patient profile"}
                </p>
              </div>
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex flex-wrap items-center gap-3">
                  <select
                    aria-label="Filter documents by category"
                    value={categoryFilter}
                    onChange={(event) =>
                      setCategoryFilter(event.target.value as DocumentCategory | "")
                    }
                    className="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-800"
                  >
                    <option value="">All Categories</option>
                    {(Object.keys(DOCUMENT_CATEGORY_LABELS) as DocumentCategory[]).map((key) => (
                      <option key={key} value={key}>
                        {DOCUMENT_CATEGORY_LABELS[key]}
                      </option>
                    ))}
                  </select>

                  <label className="inline-flex items-center gap-2 text-xs text-slate-700">
                    <input
                      type="checkbox"
                      checked={includeArchived}
                      onChange={(event) => setIncludeArchived(event.target.checked)}
                      className="rounded border-slate-300"
                    />
                    Include archived
                  </label>
                </div>

                <span className="text-xs text-slate-500">
                  {documents.length} document{documents.length === 1 ? "" : "s"}
                </span>
              </div>

              {actionFeedback ? (
                <div
                  role="status"
                  className="mb-4 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800"
                >
                  {actionFeedback}
                </div>
              ) : null}

              {actionError ? (
                <div
                  role="alert"
                  className="mb-4 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
                >
                  {actionError}
                </div>
              ) : null}

              {docsError ? (
                <div
                  role="alert"
                  className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
                >
                  {docsError}
                </div>
              ) : isLoadingDocs ? (
                <p className="py-6 text-center text-xs text-slate-500">
                  Loading authorized medical documents...
                </p>
              ) : documents.length === 0 ? (
                <p className="py-6 text-center text-xs text-slate-500">
                  {hasClinicalOrgAccess && !loadedPatientId
                    ? "No patient selected yet."
                    : "No medical documents found for the current filter."}
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                    <thead>
                      <tr className="text-slate-500">
                        <th className="py-2 pr-4 font-medium">Filename</th>
                        <th className="py-2 pr-4 font-medium">Category</th>
                        <th className="py-2 pr-4 font-medium">Date</th>
                        <th className="py-2 pr-4 font-medium">Size</th>
                        <th className="py-2 pr-4 font-medium">Status</th>
                        <th className="py-2 font-medium text-right">Actions</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {documents.map((doc) => (
                        <tr
                          key={doc.id}
                          className={
                            selectedDoc?.id === doc.id ? "bg-teal-50/40" : "hover:bg-slate-50"
                          }
                        >
                          <td className="py-3 pr-4">
                            <button
                              type="button"
                              onClick={() => handleSelectDocument(doc)}
                              className="text-left font-medium text-teal-800 hover:underline"
                            >
                              {doc.original_filename}
                            </button>
                            <div className="font-mono text-[11px] text-slate-400">
                              {doc.mime_type} · sha256:{doc.sha256_checksum.slice(0, 12)}...
                            </div>
                          </td>
                          <td className="py-3 pr-4 text-slate-700">
                            {DOCUMENT_CATEGORY_LABELS[doc.document_category] ?? doc.document_category}
                          </td>
                          <td className="py-3 pr-4 text-slate-600">
                            {doc.document_date || doc.created_at.slice(0, 10)}
                          </td>
                          <td className="py-3 pr-4 text-slate-600">
                            {formatFileSize(doc.file_size_bytes)}
                          </td>
                          <td className="py-3 pr-4">
                            <Badge variant={doc.document_status === "active" ? "normal" : "neutral"}>
                              {doc.document_status}
                            </Badge>
                          </td>
                          <td className="py-3 text-right">
                            <div className="inline-flex items-center gap-2">
                              <button
                                type="button"
                                disabled={doc.document_status !== "active" || isPreviewLoading}
                                onClick={() => void handlePreview(doc)}
                                className="rounded border border-slate-300 px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40"
                              >
                                Preview
                              </button>
                              <button
                                type="button"
                                disabled={
                                  doc.document_status !== "active" || isDownloadingId === doc.id
                                }
                                onClick={() => void handleDownload(doc)}
                                className="rounded border border-teal-300 px-2.5 py-1 text-[11px] font-medium text-teal-800 hover:bg-teal-50 disabled:opacity-40"
                              >
                                {isDownloadingId === doc.id ? "Downloading..." : "Download"}
                              </button>
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>
          ) : null}

          {user && !isViewerOnlyOrg && selectedDoc ? (
            <Card className="p-5">
              <div className="mb-4">
                <h3 className="text-sm font-semibold text-slate-900">
                  Document Detail: {selectedDoc.original_filename}
                </h3>
                <p className="mt-0.5 font-mono text-xs text-slate-500">
                  Document ID {selectedDoc.id} · Integrity SHA-256 {selectedDoc.sha256_checksum}
                </p>
              </div>
              <div className="grid gap-4 md:grid-cols-2">
                <dl className="space-y-2 text-xs">
                  <div className="flex justify-between gap-4 border-b border-slate-100 pb-1">
                    <dt className="text-slate-500">Category</dt>
                    <dd className="font-medium text-slate-800">
                      {DOCUMENT_CATEGORY_LABELS[selectedDoc.document_category] ??
                        selectedDoc.document_category}
                    </dd>
                  </div>
                  <div className="flex justify-between gap-4 border-b border-slate-100 pb-1">
                    <dt className="text-slate-500">MIME Type / Size</dt>
                    <dd className="text-slate-800">
                      {selectedDoc.mime_type} ({formatFileSize(selectedDoc.file_size_bytes)})
                    </dd>
                  </div>
                  <div className="flex justify-between gap-4 border-b border-slate-100 pb-1">
                    <dt className="text-slate-500">Document Date</dt>
                    <dd className="text-slate-800">{selectedDoc.document_date || "Not specified"}</dd>
                  </div>
                  <div className="flex justify-between gap-4 border-b border-slate-100 pb-1">
                    <dt className="text-slate-500">Uploaded Timestamp</dt>
                    <dd className="text-slate-800">{selectedDoc.created_at}</dd>
                  </div>
                  <div className="border-b border-slate-100 pb-1">
                    <dt className="text-slate-500">Description</dt>
                    <dd className="mt-1 text-slate-800">
                      {selectedDoc.description || "No clinical note provided."}
                    </dd>
                  </div>
                </dl>

                <div className="space-y-3">
                  {selectedDoc.document_status === "active" ? (
                    <div className="rounded-md border border-slate-200 bg-slate-50 p-3">
                      <label
                        htmlFor="archive-reason-input"
                        className="block text-xs font-medium text-slate-700"
                      >
                        Archive Document (Soft-Delete)
                      </label>
                      <input
                        id="archive-reason-input"
                        type="text"
                        value={archiveReason}
                        onChange={(event) => setArchiveReason(event.target.value)}
                        placeholder="Optional archival reason (audit-logged)"
                        className="mt-1 w-full rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                      />
                      <button
                        type="button"
                        disabled={isArchivingId === selectedDoc.id}
                        onClick={() => void handleArchive(selectedDoc)}
                        className="mt-2 rounded bg-rose-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-800 disabled:opacity-50"
                      >
                        {isArchivingId === selectedDoc.id ? "Archiving..." : "Archive Document"}
                      </button>
                    </div>
                  ) : (
                    <div className="rounded-md border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
                      This document was archived on {selectedDoc.archived_at ?? "N/A"}. Metadata
                      and audit logs are retained; downloads are disabled.
                    </div>
                  )}
                </div>
              </div>

              {previewUrl && previewMimeType ? (
                <div className="mt-4 rounded-lg border border-slate-200 bg-slate-950/5 p-3">
                  <div className="mb-2 flex items-center justify-between text-xs text-slate-600">
                    <span>
                      Sandboxed In-Memory Preview ({previewMimeType}) · Scripts & parent origin
                      disabled
                    </span>
                    <button
                      type="button"
                      onClick={revokePreview}
                      className="font-medium text-slate-700 underline"
                    >
                      Close Preview
                    </button>
                  </div>
                  <p className="mb-2 text-[11px] text-slate-500">
                    Uploaded files are treated as untrusted input. Sandboxed frames block active
                    PDF content and scripting; if your browser suppresses sandboxed PDFs, use
                    Download instead.
                  </p>
                  {previewMimeType === "application/pdf" ? (
                    <iframe
                      title={`Sandboxed preview of ${selectedDoc.original_filename}`}
                      src={previewUrl}
                      sandbox=""
                      referrerPolicy="no-referrer"
                      className="h-96 w-full rounded border border-slate-200 bg-white"
                    />
                  ) : previewMimeType === "image/jpeg" || previewMimeType === "image/png" ? (
                    // Using <img> intentionally for authenticated ephemeral blob: URL preview.
                    // eslint-disable-next-line @next/next/no-img-element
                    <img
                      src={previewUrl}
                      alt={selectedDoc.original_filename}
                      referrerPolicy="no-referrer"
                      className="max-h-96 rounded border border-slate-200 bg-white object-contain"
                    />
                  ) : null}
                </div>
              ) : null}
            </Card>
          ) : null}

          {user && !isViewerOnlyOrg && selectedDoc ? (
            <OcrReviewPanel
              document={selectedDoc}
              organizationId={hasClinicalOrgAccess ? activeOrganization?.id : null}
              canTriggerOcr={hasClinicalOrgAccess}
              canReview={orgRole === "doctor" || orgRole === "laboratory_staff"}
            />
          ) : null}
        </div>
      )}

      <div className="space-y-4 border-t border-slate-200 pt-6">
        <SyntheticNotice compact />

        <Card className="p-5">
          <div className="mb-4">
            <h3 className="text-sm font-semibold text-slate-900">
              Synthetic Demonstration Metadata
            </h3>
            <p className="mt-0.5 text-xs text-slate-500">
              Illustrative schema records showing future extraction-pipeline fields (disabled in
              Milestone 03B — separate from real stored documents above)
            </p>
          </div>
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead>
                <tr className="text-slate-500">
                  <th className="py-2 pr-4 font-medium">Document</th>
                  <th className="py-2 pr-4 font-medium">Synthetic Patient</th>
                  <th className="py-2 pr-4 font-medium">Category</th>
                  <th className="py-2 pr-4 font-medium">Example Key Format</th>
                  <th className="py-2 pr-4 font-medium">Size</th>
                  <th className="py-2 font-medium">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {DEMO_DOCUMENTS.map((doc) => (
                  <tr key={doc.id} className="hover:bg-slate-50">
                    <td className="py-3 pr-4">
                      <p className="font-medium text-slate-900">{doc.filename}</p>
                      <p className="text-[11px] text-slate-500">{doc.mimeType}</p>
                    </td>
                    <td className="py-3 pr-4 text-slate-700">
                      <p>{doc.patientName}</p>
                      <p className="font-mono text-[11px] text-slate-400">{doc.patientMrn}</p>
                    </td>
                    <td className="py-3 pr-4 text-slate-700">{doc.documentType}</td>
                    <td className="py-3 pr-4 font-mono text-[11px] text-slate-500">
                      {doc.storageKey}
                    </td>
                    <td className="py-3 pr-4 text-slate-600">{doc.fileSizeKb} KB</td>
                    <td className="py-3">
                      <Badge
                        variant={
                          doc.processingStatus === "Extracted"
                            ? "normal"
                            : doc.processingStatus === "Awaiting Review"
                              ? "info"
                              : "warning"
                        }
                      >
                        {doc.processingStatus}
                      </Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      </div>
    </div>
  );
}

export default function RecordsPage() {
  return (
    <Suspense
      fallback={
        <div className="rounded-lg border border-slate-200 bg-white p-6 text-xs text-slate-600 shadow-sm">
          Loading secure medical records workspace...
        </div>
      }
    >
      <RecordsPageContent />
    </Suspense>
  );
}
