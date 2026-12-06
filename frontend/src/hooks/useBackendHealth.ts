"use client";

import { useEffect, useState } from "react";
import { fetchBackendHealth } from "@/lib/api";
import type { BackendHealthStatus } from "@/types/labsense";

export function useBackendHealth(): BackendHealthStatus {
  const [health, setHealth] = useState<BackendHealthStatus>({
    status: "unreachable",
    database: "unknown",
  });

  useEffect(() => {
    const controller = new AbortController();
    fetchBackendHealth(controller.signal).then(setHealth);
    return () => controller.abort();
  }, []);

  return health;
}
