export type SyntheticBadgeVariant = "normal" | "warning" | "alert" | "info" | "neutral";

export interface DashboardMetric {
  id: string;
  label: string;
  value: number;
  sublabel: string;
  deltaLabel: string;
  tone: "blue" | "teal" | "amber" | "rose";
}

export interface SyntheticPatientRecord {
  id: string;
  mrn: string;
  displayName: string;
  dateOfBirth: string;
  sex: "Female" | "Male" | "Other";
  consentStatus: "Granted" | "Pending Renewal" | "Revoked";
  lastReportDate: string;
  reportsCount: number;
  qualityFlag: "Verified" | "Review Needed";
  isSynthetic: true;
}

export interface SyntheticMedicalDocument {
  id: string;
  patientMrn: string;
  patientName: string;
  filename: string;
  documentType: "Lab Report" | "Prescription" | "Discharge Summary";
  mimeType: string;
  fileSizeKb: number;
  storageKey: string;
  processingStatus: "Extracted" | "Awaiting Review" | "Quality Alert";
  uploadedAt: string;
  isSynthetic: true;
}

export interface LabTrendPoint {
  date: string;
  value: number;
  cohortMedian: number;
  referenceLow: number;
  referenceHigh: number;
}

export interface LabParameterSeries {
  code: string;
  name: string;
  category: string;
  unit: string;
  referenceRangeLabel: string;
  referenceLow: number;
  referenceHigh: number;
  qualityNote: string;
  points: LabTrendPoint[];
}

export interface RecentActivityItem {
  id: string;
  timestamp: string;
  actor: string;
  action: string;
  target: string;
  status: "Verified" | "Awaiting Review" | "Alert";
}

export interface BackendHealthStatus {
  status: "ok" | "degraded" | "unreachable";
  database: "connected" | "unavailable" | "unknown";
  version?: string;
}

export type UserRole = "admin" | "laboratory_staff" | "doctor" | "patient";

export interface AuthUser {
  id: string;
  email: string;
  full_name: string;
  role: UserRole;
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface AuthSessionResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  csrf_token: string;
  user: AuthUser;
}

export interface CsrfTokenResponse {
  csrf_token: string;
  has_refresh_cookie: boolean;
}

export type OrganizationType = "diagnostic_lab" | "hospital" | "clinic";
export type OrganizationStatus = "active" | "suspended" | "archived";
export type OrganizationRole = "org_admin" | "doctor" | "laboratory_staff" | "viewer";
export type MembershipStatus = "active" | "invited" | "suspended" | "revoked";

export interface UserOrganization {
  id: string;
  name: string;
  organization_type: OrganizationType;
  registration_identifier: string | null;
  status: OrganizationStatus;
  created_at: string;
  updated_at: string;
  membership_role: OrganizationRole;
  membership_status: MembershipStatus;
}

export interface PatientProfile {
  id: string;
  user_id: string | null;
  mrn: string;
  full_name: string;
  date_of_birth: string | null;
  gender: string | null;
  phone_number: string | null;
  email: string | null;
  blood_group: string | null;
  address: string | null;
  city: string | null;
  state: string | null;
  postal_code: string | null;
  country: string | null;
  emergency_contact_name: string | null;
  emergency_contact_phone: string | null;
  is_synthetic: boolean;
  created_at: string;
  updated_at: string;
}

export interface PatientProfileUpdatePayload {
  full_name?: string;
  date_of_birth?: string | null;
  gender?: string | null;
  phone_number?: string | null;
  email?: string | null;
  blood_group?: string | null;
  address?: string | null;
  city?: string | null;
  state?: string | null;
  postal_code?: string | null;
  country?: string | null;
  emergency_contact_name?: string | null;
  emergency_contact_phone?: string | null;
}

export type InvitationChannel = "email" | "sms";
export type InvitationStatus = "pending" | "accepted" | "expired" | "revoked";

export interface PatientInvitation {
  id: string;
  organization_id: string;
  delivery_channel: InvitationChannel;
  invited_email: string | null;
  invited_phone: string | null;
  external_patient_reference: string | null;
  status: InvitationStatus;
  expires_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
  revocation_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateInvitationPayload {
  delivery_channel: InvitationChannel;
  invited_email?: string | null;
  invited_phone?: string | null;
  external_patient_reference?: string | null;
  expires_in_hours?: number;
}

export interface AcceptInvitationPayload {
  invitation_token: string;
  verification_code: string;
  expected_organization_id?: string | null;
}

export interface AcceptInvitationResponse {
  organization_id: string;
  organization_name: string;
  patient_id: string;
  external_patient_reference: string | null;
  consent_granted: false;
  message: string;
}

export interface DevMailboxMessage {
  invitation_id: string;
  organization_id: string;
  organization_name: string;
  channel: InvitationChannel;
  recipient: string;
  invitation_token: string;
  verification_code: string;
  expires_at: string;
}

export interface ApiErrorDetail {
  field: string;
  message: string;
}

export interface ApiErrorEnvelope {
  error?: {
    code?: string;
    message?: string;
    request_id?: string;
    details?: ApiErrorDetail[];
  };
}

export type DocumentCategory =
  | "laboratory_report"
  | "blood_test_report"
  | "radiology_report"
  | "prescription"
  | "discharge_summary"
  | "medical_history"
  | "other";

export type DocumentStatus = "active" | "archived";

export interface MedicalDocumentRecord {
  id: string;
  patient_id: string;
  organization_id: string | null;
  uploaded_by_user_id: string | null;
  document_category: DocumentCategory;
  document_type: string;
  original_filename: string;
  mime_type: string;
  file_size_bytes: number;
  sha256_checksum: string;
  description: string | null;
  document_date: string | null;
  document_status: DocumentStatus;
  created_at: string;
  updated_at: string;
  archived_at: string | null;
}

export interface MedicalDocumentListResponse {
  items: MedicalDocumentRecord[];
  total: number;
}

export interface MedicalDocumentArchiveResponse {
  id: string;
  patient_id: string;
  organization_id: string | null;
  document_status: DocumentStatus;
  archived_at: string;
  archived_by_user_id: string | null;
  archive_reason: string | null;
}

export const DOCUMENT_CATEGORY_LABELS: Record<DocumentCategory, string> = {
  laboratory_report: "Laboratory Report",
  blood_test_report: "Blood Test Report",
  radiology_report: "Radiology Report",
  prescription: "Prescription",
  discharge_summary: "Discharge Summary",
  medical_history: "Medical History",
  other: "Other Medical Document",
};

export type ProcessingJobStatus = "queued" | "running" | "completed" | "failed";
export type CandidateReviewStatus = "pending" | "edited" | "approved" | "rejected";

export interface ExtractedPageText {
  page_number: number;
  method: string;
  text: string;
  ocr_confidence?: string | number | null;
}

export interface DocumentProcessingJob {
  id: string;
  document_id: string;
  organization_id: string;
  patient_id: string;
  status: ProcessingJobStatus;
  processing_stage: string;
  extraction_method: string | null;
  page_count: number | null;
  extracted_text: string | null;
  extracted_pages: ExtractedPageText[];
  error_code: string | null;
  error_message_safe: string | null;
  retry_count: number;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
}

export interface ExtractedLabCandidate {
  id: string;
  processing_job_id: string;
  document_id: string;
  organization_id: string;
  patient_id: string;
  test_name_original: string;
  normalized_test_name: string | null;
  result_value_original: string;
  is_numeric: boolean;
  numeric_value: string | number | null;
  unit_original: string | null;
  reference_range_original: string | null;
  printed_flag: string | null;
  specimen: string | null;
  collection_date: string | null;
  page_number: number;
  source_text: string;
  ocr_confidence: string | number | null;
  parser_confidence: string | number;
  extraction_confidence: string | number;
  needs_review: boolean;
  review_notes: string | null;
  review_status: CandidateReviewStatus;
  reviewed_by_user_id: string | null;
  reviewed_at: string | null;
  rejection_reason: string | null;
  suggested_parameter_id?: string | null;
  suggested_parameter_code?: string | null;
  suggested_parameter_name?: string | null;
  suggested_standard_unit?: string | null;
  mapping_status?: string;
  mapping_confidence?: string | number | null;
  mapping_rationale?: string | null;
  mapped_parameter_id?: string | null;
  mapped_parameter_code?: string | null;
  mapped_parameter_name?: string | null;
  mapped_standard_unit?: string | null;
  mapped_by_user_id?: string | null;
  mapped_at?: string | null;
  convert_to_standard_unit?: boolean;
  unit_compatibility?: UnitCompatibilityCheck | null;
  confirmed_test_result_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface UnitCompatibilityCheck {
  original_unit: string | null;
  normalized_original_unit: string | null;
  standard_unit: string;
  is_compatible: boolean;
  conversion_available: boolean;
  rule_id?: string | null;
  formula_description?: string | null;
  note: string;
}

export interface ConfirmedTestResultSummary {
  id: string;
  report_id: string;
  parameter_id: string | null;
  source_candidate_id: string | null;
  raw_parameter_name: string;
  numeric_value: string | number | null;
  text_value: string | null;
  unit: string;
  original_value_text?: string | null;
  original_numeric_value?: string | number | null;
  original_unit?: string | null;
  standardized_numeric_value?: string | number | null;
  standardized_unit?: string | null;
  unit_conversion_applied?: boolean;
  conversion_provenance_json?: Record<string, unknown> | null;
  lab_reference_interval_id?: string | null;
  reference_low: string | number | null;
  reference_high: string | number | null;
  reference_range_text: string | null;
  printed_flag: string | null;
  page_number: number | null;
  extraction_confidence: string | number | null;
  is_verified: boolean;
  approved_by_user_id: string | null;
  approved_at: string | null;
}

export interface ExtractedResultsListResponse {
  document_id: string;
  processing_job: DocumentProcessingJob | null;
  items: ExtractedLabCandidate[];
  confirmed_results: ConfirmedTestResultSummary[];
  total: number;
  offset: number;
  limit: number;
}

export interface CandidateEditPayload {
  test_name_original?: string;
  result_value_original?: string;
  unit_original?: string | null;
  reference_range_original?: string | null;
  printed_flag?: string | null;
}

export interface CandidateMappingReviewPayload {
  action: "confirm" | "reject";
  parameter_id?: string | null;
  convert_to_standard_unit?: boolean;
}

export interface CandidateApproveResponse {
  candidate: ExtractedLabCandidate;
  confirmed_result: ConfirmedTestResultSummary;
}

export interface TestCategoryRecord {
  slug: string;
  name: string;
  test_count: number;
}

export interface LabUnitRecord {
  id: string;
  code: string;
  display_name: string;
  dimension: string;
  is_active: boolean;
}

export interface TestParameterAliasRecord {
  id: string;
  parameter_id: string;
  canonical_test_name: string;
  canonical_test_code: string;
  alias_name: string;
  normalized_alias: string;
  is_ambiguous: boolean;
  match_priority: number;
  notes: string | null;
}

export interface UnitConversionRuleRecord {
  id: string;
  parameter_id: string;
  parameter_code: string;
  parameter_name: string;
  from_unit: string;
  to_unit: string;
  multiplier: string | number;
  offset_value: string | number;
  formula_description: string;
  scientific_basis: string;
  is_active: boolean;
}

export interface LabReferenceIntervalRecord {
  id: string;
  organization_id: string;
  parameter_id: string;
  parameter_code: string;
  parameter_name: string;
  laboratory_name: string;
  unit: string;
  interval_type: string;
  interval_disclaimer: string;
  sex_applicability: "all" | "female" | "male" | "other";
  age_min_years: string | number | null;
  age_max_years: string | number | null;
  reference_low: string | number | null;
  reference_high: string | number | null;
  reference_text: string | null;
  source_note: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface LabReferenceIntervalCreatePayload {
  parameter_id: string;
  laboratory_name: string;
  unit: string;
  sex_applicability: "all" | "female" | "male" | "other";
  age_min_years?: number | null;
  age_max_years?: number | null;
  reference_low?: number | null;
  reference_high?: number | null;
  reference_text?: string | null;
  source_note?: string | null;
}

export interface CanonicalTestSummary {
  id: string;
  code: string;
  name: string;
  category: string;
  category_slug: string | null;
  loinc_code: string | null;
  value_type: string;
  standard_unit: string;
  description: string | null;
  is_active: boolean;
  aliases: string[];
  conversion_rule_count: number;
}

export interface CanonicalTestDetail extends CanonicalTestSummary {
  alias_records: TestParameterAliasRecord[];
  conversion_rules: UnitConversionRuleRecord[];
  reference_intervals: LabReferenceIntervalRecord[];
  clinical_threshold_disclaimer: string;
}

export interface CanonicalTestListResponse {
  items: CanonicalTestSummary[];
  total: number;
  offset: number;
  limit: number;
}

export interface ReferenceIntervalEvaluationRecord {
  status: "evaluated" | "missing" | "uncertain";
  source: "linked_lab_interval" | "org_lab_interval" | "report_printed_range" | "none";
  interval_id: string | null;
  laboratory_name: string | null;
  unit: string | null;
  sex_applicability: string | null;
  age_min_years: string | number | null;
  age_max_years: string | number | null;
  reference_low: string | number | null;
  reference_high: string | number | null;
  reference_text: string | null;
  position: "within_reference" | "below_reference" | "above_reference" | "unclassified";
  rationale: string;
  disclaimer: string;
}

export interface BiomarkerMeasurementPointRecord {
  result_id: string;
  report_id: string;
  document_id: string | null;
  organization_id: string | null;
  laboratory_name: string;
  report_code: string;
  measurement_date: string;
  measurement_date_source: "collected_at" | "reported_at" | "approved_at" | "created_at";
  parameter_id: string | null;
  canonical_code: string | null;
  canonical_name: string | null;
  category: string | null;
  category_slug: string | null;
  raw_parameter_name: string;
  is_numeric: boolean;
  original_value_text: string;
  original_numeric_value: string | number | null;
  original_unit: string;
  comparable_numeric_value: string | number | null;
  comparable_unit: string | null;
  unit_conversion_applied: boolean;
  conversion_provenance?: Record<string, unknown> | null;
  chart_compatible: boolean;
  unit_compatibility_note: string;
  printed_flag: string | null;
  reference_evaluation: ReferenceIntervalEvaluationRecord;
}

export interface BiomarkerComparisonRecord {
  parameter_id: string | null;
  canonical_code: string | null;
  canonical_name: string;
  comparison_status:
    | "compared"
    | "insufficient_data"
    | "incompatible_units"
    | "qualitative_not_comparable";
  previous_measurement: BiomarkerMeasurementPointRecord | null;
  latest_measurement: BiomarkerMeasurementPointRecord | null;
  comparable_unit: string | null;
  absolute_difference: string | number | null;
  percentage_change: string | number | null;
  percentage_change_note: string | null;
  direction: "increased" | "decreased" | "unchanged" | "not_comparable";
  reference_interval_context: ReferenceIntervalEvaluationRecord | null;
  interpretation_disclaimer: string;
}

export interface AnalyticalPatternFlagRecord {
  flag_id: string;
  parameter_id: string | null;
  canonical_code: string | null;
  canonical_name: string;
  flag_type:
    | "outside_reference_interval"
    | "large_consecutive_change"
    | "monotone_consecutive_trend"
    | "sparse_or_missing_history";
  severity: "info" | "attention";
  title: string;
  explanation: string;
  rule_basis: string;
  measurement_date: string | null;
  result_id: string | null;
  non_diagnostic_notice: string;
}

export interface BiomarkerSeriesSummaryRecord {
  group_key: string;
  is_canonical: boolean;
  parameter_id: string | null;
  canonical_code: string | null;
  canonical_name: string;
  category: string | null;
  category_slug: string | null;
  standard_unit: string | null;
  display_unit: string | null;
  unit_compatible: boolean;
  unit_incompatibility_reason: string | null;
  measurement_count: number;
  latest_measurement: BiomarkerMeasurementPointRecord | null;
  previous_measurement: BiomarkerMeasurementPointRecord | null;
  comparison: BiomarkerComparisonRecord | null;
  active_reference_interval: ReferenceIntervalEvaluationRecord | null;
  measurements: BiomarkerMeasurementPointRecord[];
  flags: AnalyticalPatternFlagRecord[];
}

export interface AnalyticsCategorySummaryRecord {
  slug: string;
  name: string;
  biomarker_count: number;
  measurement_count: number;
}

export interface PatientAnalyticsOverviewRecord {
  patient_id: string;
  scope_organization_id: string | null;
  scope_mode: "patient_self_multi_lab" | "organization_scoped";
  start_date: string | null;
  end_date: string | null;
  total_verified_results: number;
  canonical_biomarker_count: number;
  unmapped_result_count: number;
  categories: AnalyticsCategorySummaryRecord[];
  series: BiomarkerSeriesSummaryRecord[];
  unmapped_results: BiomarkerMeasurementPointRecord[];
  flags: AnalyticalPatternFlagRecord[];
  non_diagnostic_disclaimer: string;
}

export interface HistoricalResultsPageRecord {
  patient_id: string;
  scope_organization_id: string | null;
  total: number;
  offset: number;
  limit: number;
  items: BiomarkerMeasurementPointRecord[];
}

export interface BiomarkerDetailRecord {
  patient_id: string;
  scope_organization_id: string | null;
  series: BiomarkerSeriesSummaryRecord;
  applicable_intervals: LabReferenceIntervalRecord[];
  non_diagnostic_disclaimer: string;
}

export interface GenerateLongitudinalReportPayload {
  title?: string;
  category_slug?: string;
  start_date?: string;
  end_date?: string;
  purpose?: string;
}

export interface GeneratedReportRecord {
  id: string;
  report_identifier: string;
  patient_id: string;
  organization_id: string | null;
  requested_by_user_id: string | null;
  requested_by_role: string;
  scope_mode: "patient_self_multi_lab" | "organization_scoped";
  purpose: string;
  title: string;
  category_slug: string | null;
  start_date: string | null;
  end_date: string | null;
  measurement_count: number;
  biomarker_count: number;
  unmapped_result_count: number;
  flag_count: number;
  summary_json: Record<string, unknown> | null;
  filename: string;
  mime_type: string;
  file_size_bytes: number;
  sha256_checksum: string;
  generated_at: string;
  created_at: string;
}

export interface GeneratedReportListResponse {
  items: GeneratedReportRecord[];
  total: number;
  offset: number;
  limit: number;
}
