"use client";

import { useRef, useState, type ChangeEvent, type DragEvent, type FormEvent } from "react";
import { Card } from "@/components/ui/Card";
import { ApiRequestError, uploadPatientDocument } from "@/lib/api";
import {
  DOCUMENT_CATEGORY_LABELS,
  type DocumentCategory,
  type MedicalDocumentRecord,
} from "@/types/labsense";

export const CLIENT_MAX_DOCUMENT_BYTES = 10 * 1024 * 1024;
const ALLOWED_MIME_TYPES = new Set(["application/pdf", "image/jpeg", "image/jpg", "image/png"]);
const ALLOWED_EXTENSIONS = [".pdf", ".jpg", ".jpeg", ".png"];
const UUID_PATTERN =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export function validateDocumentFileForClient(file: File): string | null {
  if (file.size <= 0) {
    return "Empty files cannot be uploaded.";
  }
  if (file.size > CLIENT_MAX_DOCUMENT_BYTES) {
    return "File exceeds the 10 MB maximum upload limit.";
  }
  const lowerName = file.name.toLowerCase();
  const hasAllowedExtension = ALLOWED_EXTENSIONS.some((ext) => lowerName.endsWith(ext));
  const hasAllowedMime = !file.type || ALLOWED_MIME_TYPES.has(file.type.toLowerCase());
  if (!hasAllowedExtension || !hasAllowedMime) {
    return "Unsupported file format. Only PDF, JPEG, and PNG documents are allowed.";
  }
  return null;
}

interface DocumentUploadCardProps {
  organizationId: string;
  organizationName: string;
  patientId: string;
  onUploaded: (document: MedicalDocumentRecord) => void;
}

export function DocumentUploadCard({
  organizationId,
  organizationName,
  patientId,
  onUploaded,
}: DocumentUploadCardProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [documentCategory, setDocumentCategory] = useState<DocumentCategory>("laboratory_report");
  const [documentDate, setDocumentDate] = useState<string>("");
  const [description, setDescription] = useState<string>("");
  const [isDragging, setIsDragging] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [progressPercent, setProgressPercent] = useState<number>(0);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  const handleCandidateFile = (file: File | null) => {
    setErrorMessage(null);
    setSuccessMessage(null);
    setProgressPercent(0);
    if (!file) {
      setSelectedFile(null);
      return;
    }
    const validationError = validateDocumentFileForClient(file);
    if (validationError) {
      setSelectedFile(null);
      setErrorMessage(validationError);
      return;
    }
    setSelectedFile(file);
  };

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    handleCandidateFile(file);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setIsDragging(false);
    const file = event.dataTransfer.files?.[0] ?? null;
    handleCandidateFile(file);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setErrorMessage(null);
    setSuccessMessage(null);

    if (!UUID_PATTERN.test(patientId.trim())) {
      setErrorMessage("Enter a valid target Patient UUID before uploading.");
      return;
    }
    if (!selectedFile) {
      setErrorMessage("Select a PDF, JPEG, or PNG medical document to upload.");
      return;
    }

    const validationError = validateDocumentFileForClient(selectedFile);
    if (validationError) {
      setErrorMessage(validationError);
      return;
    }

    setIsUploading(true);
    setProgressPercent(5);
    try {
      const created = await uploadPatientDocument({
        organizationId,
        patientId: patientId.trim(),
        file: selectedFile,
        documentCategory,
        description: description.trim() || undefined,
        documentDate: documentDate || undefined,
        onProgress: (percent) => setProgressPercent(percent),
      });
      setSuccessMessage(`Uploaded "${created.original_filename}" securely.`);
      setSelectedFile(null);
      setDescription("");
      setDocumentDate("");
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
      onUploaded(created);
    } catch (err) {
      if (err instanceof ApiRequestError) {
        setErrorMessage(err.message);
      } else {
        setErrorMessage("Document upload failed due to a network or server error.");
      }
      setProgressPercent(0);
    } finally {
      setIsUploading(false);
    }
  };

  return (
    <Card className="p-5">
      <div className="mb-4">
        <h3 className="text-sm font-semibold text-slate-900">Upload Medical Document</h3>
        <p className="mt-0.5 text-xs text-slate-500">
          Encrypted-at-rest private ingestion for {organizationName} (PDF, JPEG, PNG — max 10 MB)
        </p>
      </div>
      <form onSubmit={handleSubmit} className="space-y-4">
        <div
          onDragOver={(event) => {
            event.preventDefault();
            setIsDragging(true);
          }}
          onDragLeave={() => setIsDragging(false)}
          onDrop={handleDrop}
          className={`rounded-lg border-2 border-dashed p-5 text-center transition-colors ${
            isDragging
              ? "border-teal-600 bg-teal-50/70"
              : "border-slate-300 bg-slate-50/70 hover:border-slate-400"
          }`}
        >
          <input
            ref={fileInputRef}
            id="document-file-input"
            type="file"
            accept=".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png"
            onChange={handleFileChange}
            className="sr-only"
          />
          <p className="text-sm font-medium text-slate-800">
            Drag and drop a medical document here, or{" "}
            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              className="font-semibold text-teal-700 underline underline-offset-2 hover:text-teal-800"
            >
              browse files
            </button>
          </p>
          <p className="mt-1 text-xs text-slate-500">
            Structural magic-byte & MIME validation enabled (not a malware scan; files are
            treated as untrusted input). Accepted: PDF, JPEG, PNG up to 10 MB.
          </p>
          {selectedFile ? (
            <div className="mt-3 inline-flex items-center gap-3 rounded-md border border-teal-200 bg-white px-3 py-1.5 text-xs text-slate-700">
              <span className="font-medium text-slate-900">{selectedFile.name}</span>
              <span className="text-slate-500">
                {(selectedFile.size / 1024).toFixed(1)} KB
              </span>
              <button
                type="button"
                onClick={() => {
                  setSelectedFile(null);
                  if (fileInputRef.current) {
                    fileInputRef.current.value = "";
                  }
                }}
                className="text-rose-700 hover:text-rose-900"
              >
                Remove
              </button>
            </div>
          ) : null}
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <label
              htmlFor="document-category-select"
              className="block text-xs font-medium text-slate-700"
            >
              Document Category
            </label>
            <select
              id="document-category-select"
              value={documentCategory}
              onChange={(event) => setDocumentCategory(event.target.value as DocumentCategory)}
              className="mt-1 w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-teal-600 focus:outline-none"
            >
              {(Object.keys(DOCUMENT_CATEGORY_LABELS) as DocumentCategory[]).map((key) => (
                <option key={key} value={key}>
                  {DOCUMENT_CATEGORY_LABELS[key]}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="document-date-input"
              className="block text-xs font-medium text-slate-700"
            >
              Document Date (Optional)
            </label>
            <input
              id="document-date-input"
              type="date"
              value={documentDate}
              onChange={(event) => setDocumentDate(event.target.value)}
              className="mt-1 w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-teal-600 focus:outline-none"
            />
          </div>
        </div>

        <div>
          <label
            htmlFor="document-description-input"
            className="block text-xs font-medium text-slate-700"
          >
            Description / Clinical Context Note (Optional)
          </label>
          <textarea
            id="document-description-input"
            rows={2}
            maxLength={1000}
            value={description}
            onChange={(event) => setDescription(event.target.value)}
            placeholder="e.g., Fasting metabolic panel PDF from outpatient draw"
            className="mt-1 w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:border-teal-600 focus:outline-none"
          />
        </div>

        {isUploading ? (
          <div className="space-y-1">
            <div className="flex justify-between text-xs font-medium text-slate-600">
              <span>Uploading and verifying document signature...</span>
              <span>{progressPercent}%</span>
            </div>
            <div
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={progressPercent}
              className="h-2 w-full overflow-hidden rounded-full bg-slate-200"
            >
              <div
                className="h-full bg-teal-600 transition-all duration-150"
                style={{ width: `${progressPercent}%` }}
              />
            </div>
          </div>
        ) : null}

        {errorMessage ? (
          <div
            role="alert"
            className="rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
          >
            {errorMessage}
          </div>
        ) : null}

        {successMessage ? (
          <div
            role="status"
            className="rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800"
          >
            {successMessage}
          </div>
        ) : null}

        <div className="flex items-center justify-end">
          <button
            type="submit"
            disabled={isUploading || !selectedFile || !patientId.trim()}
            className="rounded-md bg-teal-700 px-4 py-2 text-sm font-medium text-white hover:bg-teal-800 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {isUploading ? "Uploading..." : "Upload Document"}
          </button>
        </div>
      </form>
    </Card>
  );
}
