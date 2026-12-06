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
