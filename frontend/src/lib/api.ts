import type { BackendHealthStatus } from "@/types/labsense";

const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL?.replace(/\/$/, "") || "http://localhost:8000";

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

export function getApiBaseUrl(): string {
  return API_BASE_URL;
}
