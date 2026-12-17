import type {
  AcceptInvitationPayload,
  AcceptInvitationResponse,
  AccountSecurityMessageResponse,
  ActiveSessionListResponse,
  ApiErrorDetail,
  ApiErrorEnvelope,
  AuthLoginResult,
  AuthSessionResponse,
  AuthUser,
  BackendHealthStatus,
  CandidateApproveResponse,
  CandidateEditPayload,
  CandidateReviewStatus,
  CreateInvitationPayload,
  CsrfTokenResponse,
  DevMailboxMessage,
  DocumentCategory,
  DocumentProcessingJob,
  ExtractedLabCandidate,
  ExtractedResultsListResponse,
  MedicalDocumentArchiveResponse,
  MedicalDocumentListResponse,
  MedicalDocumentRecord,
  MfaEnrollConfirmResponse,
  MfaEnrollStartResponse,
  MfaStatusResponse,
  PatientInvitation,
  PatientProfile,
  PatientProfileUpdatePayload,
  RevokeSessionsResponse,
  SystemInfoStatus,
  UserOrganization,
} from "@/types/labsense";

const rawApiBaseUrl = process.env.NEXT_PUBLIC_API_BASE_URL;
const API_BASE_URL =
  rawApiBaseUrl !== undefined ? rawApiBaseUrl.replace(/\/$/, "") : "http://localhost:8000";

const API_V1_PREFIX = "/api/v1";
const CSRF_COOKIE_NAME = "labsense_csrf_token";
const TOKEN_REFRESH_LEEWAY_MS = 10_000;

// Access and CSRF tokens are held exclusively in JS memory (never localStorage/sessionStorage).
let inMemoryAccessToken: string | null = null;
let inMemoryCsrfToken: string | null = null;
let accessTokenExpiresAtMs: number | null = null;
let inFlightRefresh: Promise<AuthSessionResponse> | null = null;

export class ApiRequestError extends Error {
  status: number;
  code: string;
  details?: ApiErrorDetail[];

  constructor(
    message: string,
    options: { status: number; code: string; details?: ApiErrorDetail[] },
  ) {
    super(message);
    this.name = "ApiRequestError";
    this.status = options.status;
    this.code = options.code;
    this.details = options.details;
  }
}

export function resetClientAuthState(): void {
  inMemoryAccessToken = null;
  inMemoryCsrfToken = null;
  accessTokenExpiresAtMs = null;
  inFlightRefresh = null;
}

function storeSessionTokensInMemory(session: AuthSessionResponse): void {
  inMemoryAccessToken = session.access_token;
  inMemoryCsrfToken = session.csrf_token;
  accessTokenExpiresAtMs = Date.now() + Math.max(session.expires_in, 0) * 1000;
}

function readCsrfCookie(): string | null {
  if (typeof document === "undefined") {
    return null;
  }
  const prefix = `${CSRF_COOKIE_NAME}=`;
  const parts = document.cookie.split(";");
  for (const rawPart of parts) {
    const trimmed = rawPart.trim();
    if (trimmed.startsWith(prefix)) {
      const value = trimmed.slice(prefix.length);
      return value ? decodeURIComponent(value) : null;
    }
  }
  return null;
}

function isAccessTokenExpiringSoon(): boolean {
  if (!inMemoryAccessToken || accessTokenExpiresAtMs === null) {
    return true;
  }
  return Date.now() + TOKEN_REFRESH_LEEWAY_MS >= accessTokenExpiresAtMs;
}

async function parseErrorResponse(response: Response): Promise<ApiRequestError> {
  let code = `http_${response.status}`;
  let message = "Unable to complete request. Please try again.";
  let details: ApiErrorDetail[] | undefined;

  try {
    const body = (await response.json()) as ApiErrorEnvelope;
    if (body.error) {
      code = body.error.code || code;
      message = body.error.message || message;
      details = body.error.details;
    }
  } catch {
    // Response body was not JSON; retain fallback status message.
  }

  return new ApiRequestError(message, { status: response.status, code, details });
}

async function requestJson<T>(path: string, init: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      credentials: init.credentials ?? "include",
      headers: {
        Accept: "application/json",
        ...(init.body ? { "Content-Type": "application/json" } : {}),
        ...init.headers,
      },
      cache: "no-store",
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }
    throw new ApiRequestError(
      "Cannot reach the LabSense authentication service. Verify the backend server is running.",
      { status: 0, code: "network_unreachable" },
    );
  }

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  return (await response.json()) as T;
}

export async function fetchBackendHealth(signal?: AbortSignal): Promise<BackendHealthStatus> {
  try {
    const response = await fetch(`${API_BASE_URL}/health`, {
      method: "GET",
      headers: { Accept: "application/json" },
      signal,
      cache: "no-store",
    });

    if (!response.ok) {
      return { status: "degraded", database: "unknown" };
    }

    const data = (await response.json()) as {
      status?: "ok" | "degraded";
      database?: "connected" | "unavailable";
      version?: string;
    };

    return {
      status: data.status ?? "degraded",
      database: data.database ?? "unknown",
      version: data.version,
    };
  } catch {
    return { status: "unreachable", database: "unknown" };
  }
}

export async function fetchSystemInfo(signal?: AbortSignal): Promise<SystemInfoStatus | null> {
  try {
    return await requestJson<SystemInfoStatus>(`${API_V1_PREFIX}/system/info`, {
      method: "GET",
      signal,
    });
  } catch {
    return null;
  }
}

export async function fetchCsrfState(signal?: AbortSignal): Promise<CsrfTokenResponse> {
  const data = await requestJson<CsrfTokenResponse>(`${API_V1_PREFIX}/auth/csrf`, {
    method: "GET",
    signal,
  });
  inMemoryCsrfToken = data.csrf_token;
  return data;
}

async function resolveCsrfToken(signal?: AbortSignal): Promise<string> {
  const cached = inMemoryCsrfToken || readCsrfCookie();
  if (cached) {
    inMemoryCsrfToken = cached;
    return cached;
  }
  const csrf = await fetchCsrfState(signal);
  return csrf.csrf_token;
}

export async function loginWithPassword(
  email: string,
  password: string,
  signal?: AbortSignal,
): Promise<AuthLoginResult> {
  const result = await requestJson<AuthLoginResult>(`${API_V1_PREFIX}/auth/login`, {
    method: "POST",
    body: JSON.stringify({ email, password }),
    signal,
  });
  if ("access_token" in result) {
    storeSessionTokensInMemory(result);
  }
  return result;
}

export async function verifyMfaChallenge(
  mfaChallengeToken: string,
  code: string,
  signal?: AbortSignal,
): Promise<AuthSessionResponse> {
  const session = await requestJson<AuthSessionResponse>(`${API_V1_PREFIX}/auth/mfa/challenge`, {
    method: "POST",
    body: JSON.stringify({ mfa_challenge_token: mfaChallengeToken, code }),
    signal,
  });
  storeSessionTokensInMemory(session);
  return session;
}

export async function fetchMfaStatus(signal?: AbortSignal): Promise<MfaStatusResponse> {
  return requestWithAuth<MfaStatusResponse>(`${API_V1_PREFIX}/auth/mfa/status`, {
    method: "GET",
    signal,
  });
}

export async function startMfaEnrollment(
  currentPassword?: string,
  signal?: AbortSignal,
): Promise<MfaEnrollStartResponse> {
  return requestWithAuth<MfaEnrollStartResponse>(`${API_V1_PREFIX}/auth/mfa/enroll`, {
    method: "POST",
    ...(currentPassword ? { body: JSON.stringify({ current_password: currentPassword }) } : {}),
    signal,
  });
}

export async function confirmMfaEnrollment(
  code: string,
  currentPassword?: string,
  signal?: AbortSignal,
): Promise<MfaEnrollConfirmResponse> {
  return requestWithAuth<MfaEnrollConfirmResponse>(`${API_V1_PREFIX}/auth/mfa/enroll/confirm`, {
    method: "POST",
    body: JSON.stringify({
      code,
      ...(currentPassword ? { current_password: currentPassword } : {}),
    }),
    signal,
  });
}

export async function disableMfaAccount(
  currentPassword: string,
  code: string,
  signal?: AbortSignal,
): Promise<MfaStatusResponse> {
  return requestWithAuth<MfaStatusResponse>(`${API_V1_PREFIX}/auth/mfa/disable`, {
    method: "POST",
    body: JSON.stringify({ current_password: currentPassword, code }),
    signal,
  });
}

export async function regenerateMfaRecoveryCodes(
  currentPassword: string,
  code: string,
  signal?: AbortSignal,
): Promise<MfaEnrollConfirmResponse> {
  return requestWithAuth<MfaEnrollConfirmResponse>(
    `${API_V1_PREFIX}/auth/mfa/recovery-codes/regenerate`,
    {
      method: "POST",
      body: JSON.stringify({ current_password: currentPassword, code }),
      signal,
    },
  );
}

export async function fetchActiveSessions(
  signal?: AbortSignal,
): Promise<ActiveSessionListResponse> {
  return requestWithAuth<ActiveSessionListResponse>(`${API_V1_PREFIX}/auth/sessions`, {
    method: "GET",
    signal,
  });
}

export async function revokeOtherSessions(
  signal?: AbortSignal,
): Promise<RevokeSessionsResponse> {
  return requestWithAuth<RevokeSessionsResponse>(`${API_V1_PREFIX}/auth/sessions/revoke-others`, {
    method: "POST",
    signal,
  });
}

export async function revokeSessionById(
  sessionId: string,
  signal?: AbortSignal,
): Promise<RevokeSessionsResponse> {
  return requestWithAuth<RevokeSessionsResponse>(
    `${API_V1_PREFIX}/auth/sessions/${encodeURIComponent(sessionId)}/revoke`,
    {
      method: "POST",
      signal,
    },
  );
}

export async function requestEmailVerification(
  email?: string,
  signal?: AbortSignal,
): Promise<{ message: string }> {
  return requestJson<{ message: string }>(`${API_V1_PREFIX}/auth/email-verification/request`, {
    method: "POST",
    body: JSON.stringify(email ? { email } : {}),
    signal,
  });
}

export async function confirmEmailVerification(
  token: string,
  signal?: AbortSignal,
): Promise<{ message: string }> {
  return requestJson<{ message: string }>(`${API_V1_PREFIX}/auth/email-verification/confirm`, {
    method: "POST",
    body: JSON.stringify({ token }),
    signal,
  });
}

export async function requestPasswordReset(
  email: string,
  signal?: AbortSignal,
): Promise<{ message: string }> {
  return requestJson<{ message: string }>(`${API_V1_PREFIX}/auth/password-reset/request`, {
    method: "POST",
    body: JSON.stringify({ email }),
    signal,
  });
}

export async function confirmPasswordReset(
  token: string,
  newPassword: string,
  signal?: AbortSignal,
): Promise<{ message: string }> {
  return requestJson<{ message: string }>(`${API_V1_PREFIX}/auth/password-reset/confirm`, {
    method: "POST",
    body: JSON.stringify({ token, new_password: newPassword }),
    signal,
  });
}

export async function registerAccount(
  payload: { email: string; full_name: string; password: string },
  signal?: AbortSignal,
): Promise<AuthSessionResponse | AccountSecurityMessageResponse> {
  const result = await requestJson<AuthSessionResponse | AccountSecurityMessageResponse>(
    `${API_V1_PREFIX}/auth/register`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    },
  );
  if ("access_token" in result) {
    storeSessionTokensInMemory(result);
  }
  return result;
}

export async function refreshAuthSession(signal?: AbortSignal): Promise<AuthSessionResponse> {
  if (inFlightRefresh) {
    return inFlightRefresh;
  }

  inFlightRefresh = (async () => {
    try {
      const csrfToken = await resolveCsrfToken(signal);
      const session = await requestJson<AuthSessionResponse>(`${API_V1_PREFIX}/auth/refresh`, {
        method: "POST",
        headers: {
          "X-CSRF-Token": csrfToken,
        },
        signal,
      });
      storeSessionTokensInMemory(session);
      return session;
    } catch (error) {
      if (error instanceof ApiRequestError && (error.status === 401 || error.status === 403)) {
        resetClientAuthState();
      }
      throw error;
    } finally {
      inFlightRefresh = null;
    }
  })();

  return inFlightRefresh;
}

export async function requestWithAuth<T>(
  path: string,
  init: RequestInit = {},
  organizationId?: string | null,
): Promise<T> {
  if (isAccessTokenExpiringSoon()) {
    await refreshAuthSession(init.signal ?? undefined);
  }

  const execute = () => {
    const headers: Record<string, string> = {
      Authorization: `Bearer ${inMemoryAccessToken ?? ""}`,
      ...(init.headers as Record<string, string> | undefined),
    };
    if (organizationId) {
      headers["X-Organization-ID"] = organizationId;
    }
    return requestJson<T>(path, { ...init, headers });
  };

  try {
    return await execute();
  } catch (error) {
    if (error instanceof ApiRequestError && error.status === 401) {
      await refreshAuthSession(init.signal ?? undefined);
      try {
        return await execute();
      } catch (retryError) {
        if (retryError instanceof ApiRequestError && retryError.status === 401) {
          resetClientAuthState();
        }
        throw retryError;
      }
    }
    throw error;
  }
}

export async function fetchCurrentUser(signal?: AbortSignal): Promise<AuthUser> {
  return requestWithAuth<AuthUser>(`${API_V1_PREFIX}/auth/me`, { method: "GET", signal });
}

export async function fetchMyOrganizations(signal?: AbortSignal): Promise<UserOrganization[]> {
  return requestWithAuth<UserOrganization[]>(`${API_V1_PREFIX}/organizations`, {
    method: "GET",
    signal,
  });
}

export async function fetchMyPatientProfile(signal?: AbortSignal): Promise<PatientProfile> {
  return requestWithAuth<PatientProfile>(`${API_V1_PREFIX}/patients/me`, {
    method: "GET",
    signal,
  });
}

export async function updateMyPatientProfile(
  payload: PatientProfileUpdatePayload,
  signal?: AbortSignal,
): Promise<PatientProfile> {
  return requestWithAuth<PatientProfile>(`${API_V1_PREFIX}/patients/me`, {
    method: "PUT",
    body: JSON.stringify(payload),
    signal,
  });
}

export async function fetchOrganizationInvitations(
  organizationId: string,
  signal?: AbortSignal,
): Promise<PatientInvitation[]> {
  return requestWithAuth<PatientInvitation[]>(
    `${API_V1_PREFIX}/organizations/${organizationId}/patient-invitations`,
    { method: "GET", signal },
  );
}

export async function createOrganizationInvitation(
  organizationId: string,
  payload: CreateInvitationPayload,
  signal?: AbortSignal,
): Promise<PatientInvitation> {
  return requestWithAuth<PatientInvitation>(
    `${API_V1_PREFIX}/organizations/${organizationId}/patient-invitations`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    },
  );
}

export async function revokeOrganizationInvitation(
  organizationId: string,
  invitationId: string,
  revocationReason?: string,
  signal?: AbortSignal,
): Promise<PatientInvitation> {
  return requestWithAuth<PatientInvitation>(
    `${API_V1_PREFIX}/patient-invitations/${invitationId}/revoke`,
    {
      method: "POST",
      body: JSON.stringify({ revocation_reason: revocationReason || null }),
      signal,
    },
    organizationId,
  );
}

export async function acceptPatientInvitation(
  payload: AcceptInvitationPayload,
  signal?: AbortSignal,
): Promise<AcceptInvitationResponse> {
  return requestWithAuth<AcceptInvitationResponse>(`${API_V1_PREFIX}/patient-invitations/accept`, {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export async function fetchDevInvitationMailbox(
  signal?: AbortSignal,
): Promise<DevMailboxMessage[]> {
  try {
    return await requestWithAuth<DevMailboxMessage[]>(
      `${API_V1_PREFIX}/dev/invitation-mailbox`,
      { method: "GET", signal },
    );
  } catch (err) {
    if (err instanceof ApiRequestError && (err.status === 404 || err.status === 401)) {
      return [];
    }
    throw err;
  }
}

export async function restoreAuthenticatedSession(
  signal?: AbortSignal,
): Promise<{ user: AuthUser; expiresInSeconds: number } | null> {
  const cookieCsrf = readCsrfCookie();
  if (!cookieCsrf) {
    const csrf = await fetchCsrfState(signal);
    if (!csrf.has_refresh_cookie) {
      return null;
    }
  } else {
    inMemoryCsrfToken = cookieCsrf;
  }

  try {
    const refreshed = await refreshAuthSession(signal);
    const verifiedUser = await fetchCurrentUser(signal);
    return { user: verifiedUser, expiresInSeconds: refreshed.expires_in };
  } catch (error) {
    if (error instanceof ApiRequestError && (error.status === 401 || error.status === 403)) {
      resetClientAuthState();
      return null;
    }
    throw error;
  }
}

export async function logoutAuthSession(signal?: AbortSignal): Promise<{ message: string }> {
  try {
    const csrfToken = await resolveCsrfToken(signal);
    const headers: Record<string, string> = {
      "X-CSRF-Token": csrfToken,
    };
    if (inMemoryAccessToken) {
      headers.Authorization = `Bearer ${inMemoryAccessToken}`;
    }
    return await requestJson<{ message: string }>(`${API_V1_PREFIX}/auth/logout`, {
      method: "POST",
      headers,
      signal,
    });
  } finally {
    resetClientAuthState();
  }
}

export function getApiBaseUrl(): string {
  return API_BASE_URL;
}

async function ensureFreshAccessToken(signal?: AbortSignal): Promise<string> {
  if (isAccessTokenExpiringSoon()) {
    await refreshAuthSession(signal);
  }
  return inMemoryAccessToken ?? "";
}

export async function listPatientDocuments(
  organizationId: string,
  patientId: string,
  options?: { category?: DocumentCategory | ""; includeArchived?: boolean },
  signal?: AbortSignal,
): Promise<MedicalDocumentListResponse> {
  const params = new URLSearchParams();
  if (options?.category) {
    params.set("category", options.category);
  }
  if (options?.includeArchived) {
    params.set("include_archived", "true");
  }
  const query = params.toString();
  const suffix = query ? `?${query}` : "";
  return requestWithAuth<MedicalDocumentListResponse>(
    `${API_V1_PREFIX}/organizations/${organizationId}/patients/${patientId}/documents${suffix}`,
    { method: "GET", signal },
  );
}

export async function listMyPatientDocuments(
  options?: { category?: DocumentCategory | ""; includeArchived?: boolean },
  signal?: AbortSignal,
): Promise<MedicalDocumentListResponse> {
  const params = new URLSearchParams();
  if (options?.category) {
    params.set("category", options.category);
  }
  if (options?.includeArchived) {
    params.set("include_archived", "true");
  }
  const query = params.toString();
  const suffix = query ? `?${query}` : "";
  return requestWithAuth<MedicalDocumentListResponse>(
    `${API_V1_PREFIX}/patients/me/documents${suffix}`,
    { method: "GET", signal },
  );
}

export async function fetchDocumentMetadata(
  documentId: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<MedicalDocumentRecord> {
  return requestWithAuth<MedicalDocumentRecord>(
    `${API_V1_PREFIX}/documents/${documentId}`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function archiveMedicalDocument(
  documentId: string,
  options?: { archiveReason?: string; organizationId?: string | null },
  signal?: AbortSignal,
): Promise<MedicalDocumentArchiveResponse> {
  return requestWithAuth<MedicalDocumentArchiveResponse>(
    `${API_V1_PREFIX}/documents/${documentId}`,
    {
      method: "DELETE",
      body: JSON.stringify({ archive_reason: options?.archiveReason || null }),
      signal,
    },
    options?.organizationId,
  );
}

const SAFE_PREVIEW_MIME_TYPES = new Set(["application/pdf", "image/jpeg", "image/png"]);

async function fetchAuthorizedBinaryPath(
  path: string,
  fallbackFilename: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string; mimeType: string }> {
  await ensureFreshAccessToken(signal);

  const performFetch = async () => {
    const headers: Record<string, string> = {
      Authorization: `Bearer ${inMemoryAccessToken ?? ""}`,
    };
    if (organizationId) {
      headers["X-Organization-ID"] = organizationId;
    }
    return fetch(`${API_BASE_URL}${API_V1_PREFIX}${path}`, {
      method: "GET",
      credentials: "include",
      headers,
      cache: "no-store",
      signal,
    });
  };

  let response = await performFetch();
  if (response.status === 401) {
    await refreshAuthSession(signal);
    response = await performFetch();
  }

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  const disposition = response.headers.get("Content-Disposition") ?? "";
  const filenameMatch = /filename="([^"]+)"/i.exec(disposition);
  const filename = filenameMatch?.[1] || fallbackFilename;
  const rawMime = response.headers.get("Content-Type") || "application/octet-stream";
  const normalizedMime = rawMime.split(";")[0]?.trim().toLowerCase() || "application/octet-stream";
  const blob = await response.blob();
  return { blob, filename, mimeType: normalizedMime };
}

async function fetchDocumentBinaryStream(
  documentId: string,
  action: "download" | "preview",
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string; mimeType: string }> {
  return fetchAuthorizedBinaryPath(
    `/documents/${documentId}/${action}`,
    `document-${documentId}`,
    organizationId,
    signal,
  );
}

export async function downloadDocumentBlob(
  documentId: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string; mimeType: string }> {
  return fetchDocumentBinaryStream(documentId, "download", organizationId, signal);
}

export async function previewDocumentBlob(
  documentId: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string; mimeType: string }> {
  const result = await fetchDocumentBinaryStream(documentId, "preview", organizationId, signal);
  const effectiveMime = result.mimeType || result.blob.type.split(";")[0]?.trim().toLowerCase() || "";
  if (!SAFE_PREVIEW_MIME_TYPES.has(effectiveMime)) {
    throw new ApiRequestError(
      "Unsupported media type returned for sandboxed preview. Download blocked.",
      { status: 415, code: "unsafe_preview_mime_type" },
    );
  }
  return { ...result, mimeType: effectiveMime };
}

function sendFormDataWithProgress(
  url: string,
  formData: FormData,
  token: string,
  onProgress?: (percent: number) => void,
  signal?: AbortSignal,
): Promise<{ status: number; responseText: string }> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url, true);
    xhr.withCredentials = true;
    xhr.setRequestHeader("Authorization", `Bearer ${token}`);
    xhr.setRequestHeader("Accept", "application/json");

    if (xhr.upload && onProgress) {
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && event.total > 0) {
          onProgress(Math.min(100, Math.round((event.loaded / event.total) * 100)));
        }
      };
    }

    const abortHandler = () => {
      xhr.abort();
      reject(new DOMException("Upload aborted", "AbortError"));
    };
    if (signal) {
      if (signal.aborted) {
        abortHandler();
        return;
      }
      signal.addEventListener("abort", abortHandler, { once: true });
    }

    xhr.onload = () => {
      signal?.removeEventListener("abort", abortHandler);
      resolve({ status: xhr.status, responseText: xhr.responseText || "" });
    };
    xhr.onerror = () => {
      signal?.removeEventListener("abort", abortHandler);
      reject(
        new ApiRequestError(
          "Cannot reach the LabSense upload service. Verify the backend server is running.",
          { status: 0, code: "network_unreachable" },
        ),
      );
    };

    xhr.send(formData);
  });
}

function parseXhrError(statusCode: number, responseText: string): ApiRequestError {
  let code = `http_${statusCode}`;
  let message = "Document upload failed. Please check the file and try again.";
  let details: ApiErrorDetail[] | undefined;
  try {
    const parsed = JSON.parse(responseText) as ApiErrorEnvelope;
    if (parsed.error) {
      code = parsed.error.code || code;
      message = parsed.error.message || message;
      details = parsed.error.details;
    }
  } catch {
    // Non-JSON error body; keep fallback.
  }
  return new ApiRequestError(message, { status: statusCode, code, details });
}

export async function uploadPatientDocument(params: {
  organizationId: string;
  patientId: string;
  file: File;
  documentCategory: DocumentCategory;
  description?: string;
  documentDate?: string;
  onProgress?: (percent: number) => void;
  signal?: AbortSignal;
}): Promise<MedicalDocumentRecord> {
  const buildForm = () => {
    const formData = new FormData();
    formData.append("file", params.file);
    formData.append("document_category", params.documentCategory);
    if (params.description?.trim()) {
      formData.append("description", params.description.trim());
    }
    if (params.documentDate) {
      formData.append("document_date", params.documentDate);
    }
    return formData;
  };

  const url = `${API_BASE_URL}${API_V1_PREFIX}/organizations/${params.organizationId}/patients/${params.patientId}/documents`;
  const token = await ensureFreshAccessToken(params.signal);
  let result = await sendFormDataWithProgress(
    url,
    buildForm(),
    token,
    params.onProgress,
    params.signal,
  );

  if (result.status === 401) {
    const refreshed = await refreshAuthSession(params.signal);
    result = await sendFormDataWithProgress(
      url,
      buildForm(),
      refreshed.access_token,
      params.onProgress,
      params.signal,
    );
  }

  if (result.status < 200 || result.status >= 300) {
    throw parseXhrError(result.status, result.responseText);
  }

  params.onProgress?.(100);
  return JSON.parse(result.responseText) as MedicalDocumentRecord;
}

export async function startDocumentOcrProcessing(
  documentId: string,
  options?: { forceReprocess?: boolean; organizationId?: string | null },
  signal?: AbortSignal,
): Promise<DocumentProcessingJob> {
  return requestWithAuth<DocumentProcessingJob>(
    `${API_V1_PREFIX}/documents/${documentId}/process`,
    {
      method: "POST",
      body: JSON.stringify({ force_reprocess: Boolean(options?.forceReprocess) }),
      signal,
    },
    options?.organizationId,
  );
}

export async function fetchDocumentProcessingStatus(
  documentId: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<DocumentProcessingJob> {
  return requestWithAuth<DocumentProcessingJob>(
    `${API_V1_PREFIX}/documents/${documentId}/processing`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function fetchExtractedResults(
  documentId: string,
  options?: {
    reviewStatus?: CandidateReviewStatus | "";
    organizationId?: string | null;
    offset?: number;
    limit?: number;
  },
  signal?: AbortSignal,
): Promise<ExtractedResultsListResponse> {
  const params = new URLSearchParams();
  if (options?.reviewStatus) {
    params.set("review_status", options.reviewStatus);
  }
  if (typeof options?.offset === "number") {
    params.set("offset", String(options.offset));
  }
  if (typeof options?.limit === "number") {
    params.set("limit", String(options.limit));
  }
  const query = params.toString();
  const suffix = query ? `?${query}` : "";
  return requestWithAuth<ExtractedResultsListResponse>(
    `${API_V1_PREFIX}/documents/${documentId}/extracted-results${suffix}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function editExtractedCandidate(
  candidateId: string,
  payload: CandidateEditPayload,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<ExtractedLabCandidate> {
  return requestWithAuth<ExtractedLabCandidate>(
    `${API_V1_PREFIX}/extracted-results/${candidateId}`,
    {
      method: "PUT",
      body: JSON.stringify(payload),
      signal,
    },
    organizationId,
  );
}

export async function approveExtractedCandidate(
  candidateId: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<CandidateApproveResponse> {
  return requestWithAuth<CandidateApproveResponse>(
    `${API_V1_PREFIX}/extracted-results/${candidateId}/approve`,
    { method: "POST", signal },
    organizationId,
  );
}

export async function rejectExtractedCandidate(
  candidateId: string,
  rejectionReason?: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<ExtractedLabCandidate> {
  return requestWithAuth<ExtractedLabCandidate>(
    `${API_V1_PREFIX}/extracted-results/${candidateId}/reject`,
    {
      method: "POST",
      body: JSON.stringify({ rejection_reason: rejectionReason || null }),
      signal,
    },
    organizationId,
  );
}

export async function reviewCandidateMapping(
  candidateId: string,
  payload: import("@/types/labsense").CandidateMappingReviewPayload,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<ExtractedLabCandidate> {
  return requestWithAuth<ExtractedLabCandidate>(
    `${API_V1_PREFIX}/extracted-results/${candidateId}/mapping`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    },
    organizationId,
  );
}

export async function fetchTestCategories(
  signal?: AbortSignal,
): Promise<import("@/types/labsense").TestCategoryRecord[]> {
  return requestWithAuth<import("@/types/labsense").TestCategoryRecord[]>(
    `${API_V1_PREFIX}/catalogue/categories`,
    { method: "GET", signal },
  );
}

export async function searchCanonicalTests(
  options?: { q?: string; categorySlug?: string; offset?: number; limit?: number },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").CanonicalTestListResponse> {
  const params = new URLSearchParams();
  if (options?.q?.trim()) {
    params.set("q", options.q.trim());
  }
  if (options?.categorySlug) {
    params.set("category_slug", options.categorySlug);
  }
  if (typeof options?.offset === "number") {
    params.set("offset", String(options.offset));
  }
  if (typeof options?.limit === "number") {
    params.set("limit", String(options.limit));
  }
  const suffix = params.toString() ? `?${params.toString()}` : "";
  return requestWithAuth<import("@/types/labsense").CanonicalTestListResponse>(
    `${API_V1_PREFIX}/catalogue/tests${suffix}`,
    { method: "GET", signal },
  );
}

export async function fetchCanonicalTestDetail(
  parameterId: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").CanonicalTestDetail> {
  return requestWithAuth<import("@/types/labsense").CanonicalTestDetail>(
    `${API_V1_PREFIX}/catalogue/tests/${parameterId}`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function fetchLabUnits(
  signal?: AbortSignal,
): Promise<import("@/types/labsense").LabUnitRecord[]> {
  return requestWithAuth<import("@/types/labsense").LabUnitRecord[]>(
    `${API_V1_PREFIX}/catalogue/units`,
    { method: "GET", signal },
  );
}

export async function fetchConversionRules(
  parameterId?: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").UnitConversionRuleRecord[]> {
  const suffix = parameterId ? `?parameter_id=${encodeURIComponent(parameterId)}` : "";
  return requestWithAuth<import("@/types/labsense").UnitConversionRuleRecord[]>(
    `${API_V1_PREFIX}/catalogue/conversion-rules${suffix}`,
    { method: "GET", signal },
  );
}

export async function fetchLabReferenceIntervals(
  organizationId: string,
  parameterId?: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").LabReferenceIntervalRecord[]> {
  const suffix = parameterId ? `?parameter_id=${encodeURIComponent(parameterId)}` : "";
  return requestWithAuth<import("@/types/labsense").LabReferenceIntervalRecord[]>(
    `${API_V1_PREFIX}/catalogue/reference-intervals${suffix}`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function createLabReferenceInterval(
  payload: import("@/types/labsense").LabReferenceIntervalCreatePayload,
  organizationId: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").LabReferenceIntervalRecord> {
  return requestWithAuth<import("@/types/labsense").LabReferenceIntervalRecord>(
    `${API_V1_PREFIX}/catalogue/reference-intervals`,
    {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    },
    organizationId,
  );
}

export async function deactivateLabReferenceInterval(
  intervalId: string,
  organizationId: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").LabReferenceIntervalRecord> {
  return requestWithAuth<import("@/types/labsense").LabReferenceIntervalRecord>(
    `${API_V1_PREFIX}/catalogue/reference-intervals/${intervalId}`,
    {
      method: "PATCH",
      body: JSON.stringify({ is_active: false }),
      signal,
    },
    organizationId,
  );
}

function buildAnalyticsQuery(options?: {
  categorySlug?: string;
  startDate?: string;
  endDate?: string;
  parameterId?: string;
  offset?: number;
  limit?: number;
  previousResultId?: string;
  latestResultId?: string;
}): string {
  const params = new URLSearchParams();
  if (options?.categorySlug) {
    params.set("category_slug", options.categorySlug);
  }
  if (options?.startDate) {
    params.set("start_date", options.startDate);
  }
  if (options?.endDate) {
    params.set("end_date", options.endDate);
  }
  if (options?.parameterId) {
    params.set("parameter_id", options.parameterId);
  }
  if (typeof options?.offset === "number") {
    params.set("offset", String(options.offset));
  }
  if (typeof options?.limit === "number") {
    params.set("limit", String(options.limit));
  }
  if (options?.previousResultId) {
    params.set("previous_result_id", options.previousResultId);
  }
  if (options?.latestResultId) {
    params.set("latest_result_id", options.latestResultId);
  }
  const str = params.toString();
  return str ? `?${str}` : "";
}

export async function fetchMyAnalyticsOverview(
  options?: {
    categorySlug?: string;
    startDate?: string;
    endDate?: string;
    organizationId?: string | null;
  },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").PatientAnalyticsOverviewRecord> {
  const query = buildAnalyticsQuery(options);
  return requestWithAuth<import("@/types/labsense").PatientAnalyticsOverviewRecord>(
    `${API_V1_PREFIX}/analytics/patients/me/overview${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function fetchPatientAnalyticsOverview(
  patientId: string,
  options?: {
    categorySlug?: string;
    startDate?: string;
    endDate?: string;
    organizationId?: string | null;
  },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").PatientAnalyticsOverviewRecord> {
  const query = buildAnalyticsQuery(options);
  return requestWithAuth<import("@/types/labsense").PatientAnalyticsOverviewRecord>(
    `${API_V1_PREFIX}/analytics/patients/${patientId}/overview${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function fetchBiomarkerDetail(
  patientId: string,
  parameterId: string,
  options?: {
    startDate?: string;
    endDate?: string;
    organizationId?: string | null;
  },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").BiomarkerDetailRecord> {
  const query = buildAnalyticsQuery(options);
  return requestWithAuth<import("@/types/labsense").BiomarkerDetailRecord>(
    `${API_V1_PREFIX}/analytics/patients/${patientId}/biomarkers/${parameterId}${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function compareBiomarkerMeasurements(
  patientId: string,
  parameterId: string,
  options?: {
    previousResultId?: string;
    latestResultId?: string;
    organizationId?: string | null;
  },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").BiomarkerComparisonRecord> {
  const query = buildAnalyticsQuery(options);
  return requestWithAuth<import("@/types/labsense").BiomarkerComparisonRecord>(
    `${API_V1_PREFIX}/analytics/patients/${patientId}/biomarkers/${parameterId}/compare${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function fetchPatientHistoricalResults(
  patientId: string,
  options?: {
    parameterId?: string;
    categorySlug?: string;
    startDate?: string;
    endDate?: string;
    offset?: number;
    limit?: number;
    organizationId?: string | null;
  },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").HistoricalResultsPageRecord> {
  const query = buildAnalyticsQuery(options);
  return requestWithAuth<import("@/types/labsense").HistoricalResultsPageRecord>(
    `${API_V1_PREFIX}/analytics/patients/${patientId}/results${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function generateMyLongitudinalReport(
  payload: import("@/types/labsense").GenerateLongitudinalReportPayload,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").GeneratedReportRecord> {
  return requestWithAuth<import("@/types/labsense").GeneratedReportRecord>(
    `${API_V1_PREFIX}/reports/patients/me`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function generatePatientLongitudinalReport(
  patientId: string,
  payload: import("@/types/labsense").GenerateLongitudinalReportPayload,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").GeneratedReportRecord> {
  return requestWithAuth<import("@/types/labsense").GeneratedReportRecord>(
    `${API_V1_PREFIX}/reports/patients/${patientId}`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function listMyGeneratedReports(
  options?: { offset?: number; limit?: number; organizationId?: string | null },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").GeneratedReportListResponse> {
  const query = buildAnalyticsQuery({ offset: options?.offset, limit: options?.limit });
  return requestWithAuth<import("@/types/labsense").GeneratedReportListResponse>(
    `${API_V1_PREFIX}/reports/patients/me${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function listPatientGeneratedReports(
  patientId: string,
  options?: { offset?: number; limit?: number; organizationId?: string | null },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").GeneratedReportListResponse> {
  const query = buildAnalyticsQuery({ offset: options?.offset, limit: options?.limit });
  return requestWithAuth<import("@/types/labsense").GeneratedReportListResponse>(
    `${API_V1_PREFIX}/reports/patients/${patientId}${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function downloadGeneratedReportBlob(
  reportId: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<{ blob: Blob; filename: string; mimeType: string }> {
  return fetchAuthorizedBinaryPath(
    `/reports/${reportId}/download`,
    `labsense-report-${reportId}.pdf`,
    organizationId,
    signal,
  );
}

export async function generateMyAiSummary(
  payload: import("@/types/labsense").GenerateAiSummaryPayload,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").AiSummaryRecord> {
  return requestWithAuth<import("@/types/labsense").AiSummaryRecord>(
    `${API_V1_PREFIX}/ai-summaries/patients/me`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function generatePatientAiSummary(
  patientId: string,
  payload: import("@/types/labsense").GenerateAiSummaryPayload,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").AiSummaryRecord> {
  return requestWithAuth<import("@/types/labsense").AiSummaryRecord>(
    `${API_V1_PREFIX}/ai-summaries/patients/${patientId}`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function listMyAiSummaries(
  options?: { offset?: number; limit?: number; organizationId?: string | null },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").AiSummaryListResponse> {
  const query = buildAnalyticsQuery({ offset: options?.offset, limit: options?.limit });
  return requestWithAuth<import("@/types/labsense").AiSummaryListResponse>(
    `${API_V1_PREFIX}/ai-summaries/patients/me${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function listPatientAiSummaries(
  patientId: string,
  options?: { offset?: number; limit?: number; organizationId?: string | null },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").AiSummaryListResponse> {
  const query = buildAnalyticsQuery({ offset: options?.offset, limit: options?.limit });
  return requestWithAuth<import("@/types/labsense").AiSummaryListResponse>(
    `${API_V1_PREFIX}/ai-summaries/patients/${patientId}${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function deleteAiSummary(
  summaryId: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<void> {
  await requestWithAuth<void>(
    `${API_V1_PREFIX}/ai-summaries/${summaryId}`,
    { method: "DELETE", signal },
    organizationId,
  );
}

function buildFhirBundleQuery(options?: {
  bundleType?: string;
  startDate?: string;
  endDate?: string;
  includeDocuments?: boolean;
  includeConsents?: boolean;
}): string {
  const params = new URLSearchParams();
  if (options?.bundleType) {
    params.set("bundle_type", options.bundleType);
  }
  if (options?.startDate) {
    params.set("start_date", options.startDate);
  }
  if (options?.endDate) {
    params.set("end_date", options.endDate);
  }
  if (typeof options?.includeDocuments === "boolean") {
    params.set("include_documents", String(options.includeDocuments));
  }
  if (typeof options?.includeConsents === "boolean") {
    params.set("include_consents", String(options.includeConsents));
  }
  const str = params.toString();
  return str ? `?${str}` : "";
}

export async function fetchFhirCapabilities(
  signal?: AbortSignal,
): Promise<import("@/types/labsense").FhirCapabilitiesRecord> {
  return requestWithAuth<import("@/types/labsense").FhirCapabilitiesRecord>(
    `${API_V1_PREFIX}/fhir/capabilities`,
    { method: "GET", signal },
  );
}

export async function fetchMyFhirBundle(
  options?: {
    bundleType?: string;
    startDate?: string;
    endDate?: string;
    includeDocuments?: boolean;
    includeConsents?: boolean;
    organizationId?: string | null;
  },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").FhirExportEnvelopeRecord> {
  const query = buildFhirBundleQuery(options);
  return requestWithAuth<import("@/types/labsense").FhirExportEnvelopeRecord>(
    `${API_V1_PREFIX}/fhir/patients/me/bundle${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function fetchPatientFhirBundle(
  patientId: string,
  options?: {
    bundleType?: string;
    startDate?: string;
    endDate?: string;
    includeDocuments?: boolean;
    includeConsents?: boolean;
    organizationId?: string | null;
  },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").FhirExportEnvelopeRecord> {
  const query = buildFhirBundleQuery(options);
  return requestWithAuth<import("@/types/labsense").FhirExportEnvelopeRecord>(
    `${API_V1_PREFIX}/fhir/patients/${patientId}/bundle${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function fetchFhirSingleResource(
  pathSegment: string,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").FhirExportEnvelopeRecord> {
  return requestWithAuth<import("@/types/labsense").FhirExportEnvelopeRecord>(
    `${API_V1_PREFIX}/fhir/${pathSegment}`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function validateFhirResource(
  payload: import("@/types/labsense").FhirValidatePayload,
  organizationId?: string | null,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").FhirValidationRecord> {
  return requestWithAuth<import("@/types/labsense").FhirValidationRecord>(
    `${API_V1_PREFIX}/fhir/validate`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function listMyFhirExports(
  options?: { offset?: number; limit?: number; organizationId?: string | null },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").FhirExportHistoryResponse> {
  const query = buildAnalyticsQuery({ offset: options?.offset, limit: options?.limit });
  return requestWithAuth<import("@/types/labsense").FhirExportHistoryResponse>(
    `${API_V1_PREFIX}/fhir/patients/me/exports${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function listPatientFhirExports(
  patientId: string,
  options?: { offset?: number; limit?: number; organizationId?: string | null },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").FhirExportHistoryResponse> {
  const query = buildAnalyticsQuery({ offset: options?.offset, limit: options?.limit });
  return requestWithAuth<import("@/types/labsense").FhirExportHistoryResponse>(
    `${API_V1_PREFIX}/fhir/patients/${patientId}/exports${query}`,
    { method: "GET", signal },
    options?.organizationId,
  );
}

export async function listOrganizationIntegrations(
  organizationId: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").ExternalIntegrationListResponse> {
  return requestWithAuth<import("@/types/labsense").ExternalIntegrationListResponse>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function createOrganizationIntegration(
  organizationId: string,
  payload: import("@/types/labsense").CreateExternalIntegrationPayload,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").ExternalIntegrationRecord> {
  return requestWithAuth<import("@/types/labsense").ExternalIntegrationRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function discoverOrganizationIntegration(
  organizationId: string,
  integrationId: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").ExternalIntegrationRecord> {
  return requestWithAuth<import("@/types/labsense").ExternalIntegrationRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations/${integrationId}/discover`,
    { method: "POST", signal },
    organizationId,
  );
}

export async function initiateSmartAuthorize(
  organizationId: string,
  integrationId: string,
  payload?: { redirect_uri?: string | null; scopes?: string | null },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").SmartAuthorizeResponseRecord> {
  return requestWithAuth<import("@/types/labsense").SmartAuthorizeResponseRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations/${integrationId}/smart/authorize`,
    { method: "POST", body: JSON.stringify(payload ?? {}), signal },
    organizationId,
  );
}

export async function completeSmartCallback(
  organizationId: string,
  integrationId: string,
  payload: { code: string; state: string },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").ExternalIntegrationRecord> {
  return requestWithAuth<import("@/types/labsense").ExternalIntegrationRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations/${integrationId}/smart/callback`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function refreshIntegrationToken(
  organizationId: string,
  integrationId: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").ExternalIntegrationRecord> {
  return requestWithAuth<import("@/types/labsense").ExternalIntegrationRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations/${integrationId}/smart/refresh`,
    { method: "POST", signal },
    organizationId,
  );
}

export async function revokeIntegrationToken(
  organizationId: string,
  integrationId: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").ExternalIntegrationRecord> {
  return requestWithAuth<import("@/types/labsense").ExternalIntegrationRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations/${integrationId}/smart/revoke`,
    { method: "POST", signal },
    organizationId,
  );
}

export async function queueOutboundFhirTransfer(
  organizationId: string,
  integrationId: string,
  patientId: string,
  payload: import("@/types/labsense").OutboundTransferCreatePayload,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").OutboundTransferJobRecord> {
  return requestWithAuth<import("@/types/labsense").OutboundTransferJobRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations/${integrationId}/patients/${patientId}/transfers`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function listIntegrationTransfers(
  organizationId: string,
  options?: { integrationId?: string | null; offset?: number; limit?: number },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").OutboundTransferListResponse> {
  const query = buildAnalyticsQuery({ offset: options?.offset, limit: options?.limit });
  const basePath = options?.integrationId
    ? `${API_V1_PREFIX}/organizations/${organizationId}/integrations/${options.integrationId}/transfers`
    : `${API_V1_PREFIX}/organizations/${organizationId}/integrations/transfers`;
  return requestWithAuth<import("@/types/labsense").OutboundTransferListResponse>(
    `${basePath}${query}`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function configureInboundIntegration(
  organizationId: string,
  integrationId: string,
  payload: { enabled: boolean; rotate_signing_secret?: boolean },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundIntegrationConfigRecord> {
  return requestWithAuth<import("@/types/labsense").InboundIntegrationConfigRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations/${integrationId}/inbound/configure`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function submitInboundFhirPayload(
  organizationId: string,
  integrationId: string,
  payload: Record<string, unknown>,
  idempotencyKey?: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundJobRecord> {
  const headers: Record<string, string> = {};
  if (idempotencyKey?.trim()) {
    headers["Idempotency-Key"] = idempotencyKey.trim();
  }
  return requestWithAuth<import("@/types/labsense").InboundJobRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/integrations/${integrationId}/inbound`,
    {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
      signal,
    },
    organizationId,
  );
}

export async function listInboundJobs(
  organizationId: string,
  options?: { status?: string; offset?: number; limit?: number },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundJobListResponse> {
  const params = new URLSearchParams();
  if (options?.status) {
    params.set("status", options.status);
  }
  if (typeof options?.offset === "number") {
    params.set("offset", String(options.offset));
  }
  if (typeof options?.limit === "number") {
    params.set("limit", String(options.limit));
  }
  const suffix = params.toString() ? `?${params.toString()}` : "";
  return requestWithAuth<import("@/types/labsense").InboundJobListResponse>(
    `${API_V1_PREFIX}/organizations/${organizationId}/inbound-fhir/jobs${suffix}`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function listInboundQuarantineItems(
  organizationId: string,
  options?: {
    reviewStatus?: string;
    resourceType?: string;
    offset?: number;
    limit?: number;
  },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundQuarantineItemListResponse> {
  const params = new URLSearchParams();
  if (options?.reviewStatus) {
    params.set("review_status", options.reviewStatus);
  }
  if (options?.resourceType) {
    params.set("resource_type", options.resourceType);
  }
  if (typeof options?.offset === "number") {
    params.set("offset", String(options.offset));
  }
  if (typeof options?.limit === "number") {
    params.set("limit", String(options.limit));
  }
  const suffix = params.toString() ? `?${params.toString()}` : "";
  return requestWithAuth<import("@/types/labsense").InboundQuarantineItemListResponse>(
    `${API_V1_PREFIX}/organizations/${organizationId}/inbound-fhir/items${suffix}`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function getInboundQuarantineItemDetail(
  organizationId: string,
  itemId: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundQuarantineItemDetailRecord> {
  return requestWithAuth<import("@/types/labsense").InboundQuarantineItemDetailRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/inbound-fhir/items/${itemId}`,
    { method: "GET", signal },
    organizationId,
  );
}

export async function matchInboundItemPatient(
  organizationId: string,
  itemId: string,
  payload: { patient_id: string; notes?: string },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundQuarantineItemRecord> {
  return requestWithAuth<import("@/types/labsense").InboundQuarantineItemRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/inbound-fhir/items/${itemId}/match-patient`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function approveInboundItem(
  organizationId: string,
  itemId: string,
  payload?: { notes?: string; override_parameter_id?: string | null },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundQuarantineItemRecord> {
  return requestWithAuth<import("@/types/labsense").InboundQuarantineItemRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/inbound-fhir/items/${itemId}/approve`,
    { method: "POST", body: JSON.stringify(payload ?? {}), signal },
    organizationId,
  );
}

export async function rejectInboundItem(
  organizationId: string,
  itemId: string,
  payload: { rejection_reason?: string; notes?: string },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundQuarantineItemRecord> {
  return requestWithAuth<import("@/types/labsense").InboundQuarantineItemRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/inbound-fhir/items/${itemId}/reject`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function requestInboundAdditionalReview(
  organizationId: string,
  itemId: string,
  payload: { notes?: string },
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundQuarantineItemRecord> {
  return requestWithAuth<import("@/types/labsense").InboundQuarantineItemRecord>(
    `${API_V1_PREFIX}/organizations/${organizationId}/inbound-fhir/items/${itemId}/request-review`,
    { method: "POST", body: JSON.stringify(payload), signal },
    organizationId,
  );
}

export async function recoverInboundJobs(
  organizationId: string,
  signal?: AbortSignal,
): Promise<import("@/types/labsense").InboundRecoveryResponse> {
  return requestWithAuth<import("@/types/labsense").InboundRecoveryResponse>(
    `${API_V1_PREFIX}/organizations/${organizationId}/inbound-fhir/jobs/recover`,
    { method: "POST", signal },
    organizationId,
  );
}
