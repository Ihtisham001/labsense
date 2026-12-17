"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import {
  fetchMyOrganizations,
  resetClientAuthState,
  restoreAuthenticatedSession,
} from "@/lib/api";
import type { AuthUser, UserOrganization } from "@/types/labsense";

interface TenantContextValue {
  user: AuthUser | null;
  organizations: UserOrganization[];
  activeOrganizationId: string | null;
  activeOrganization: UserOrganization | null;
  isLoading: boolean;
  setActiveOrganizationId: (organizationId: string | null) => void;
  setAuthenticatedContext: (user: AuthUser | null, orgs?: UserOrganization[]) => void;
  refreshOrganizations: () => Promise<void>;
}

const TenantContext = createContext<TenantContextValue>({
  user: null,
  organizations: [],
  activeOrganizationId: null,
  activeOrganization: null,
  isLoading: false,
  setActiveOrganizationId: () => undefined,
  setAuthenticatedContext: () => undefined,
  refreshOrganizations: async () => undefined,
});

export function TenantProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<AuthUser | null>(null);
  const [organizations, setOrganizations] = useState<UserOrganization[]>([]);
  const [activeOrganizationId, setActiveOrganizationIdState] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(true);

  const syncOrganizations = useCallback((orgs: UserOrganization[]) => {
    setOrganizations(orgs);
    setActiveOrganizationIdState((prev) => {
      if (prev && orgs.some((org) => org.id === prev)) {
        return prev;
      }
      return orgs[0]?.id ?? null;
    });
  }, []);

  const refreshOrganizations = useCallback(async () => {
    try {
      const orgs = await fetchMyOrganizations();
      syncOrganizations(orgs);
    } catch {
      syncOrganizations([]);
    }
  }, [syncOrganizations]);

  const setAuthenticatedContext = useCallback(
    (nextUser: AuthUser | null, nextOrgs?: UserOrganization[]) => {
      setUser(nextUser);
      if (!nextUser) {
        syncOrganizations([]);
        if (typeof window !== "undefined") {
          try {
            window.sessionStorage.removeItem("labsense_smart_oauth_pending");
          } catch {
            // ignore storage errors
          }
        }
        return;
      }
      if (nextOrgs) {
        syncOrganizations(nextOrgs);
      }
    },
    [syncOrganizations],
  );

  useEffect(() => {
    const controller = new AbortController();

    async function bootstrapSession() {
      try {
        const restored = await restoreAuthenticatedSession(controller.signal);
        if (restored) {
          setUser(restored.user);
          const orgs = await fetchMyOrganizations(controller.signal).catch(() => []);
          syncOrganizations(orgs);
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        resetClientAuthState();
        setUser(null);
        syncOrganizations([]);
      } finally {
        setIsLoading(false);
      }
    }

    void bootstrapSession();
    return () => controller.abort();
  }, [syncOrganizations]);

  const activeOrganization = useMemo(
    () => organizations.find((org) => org.id === activeOrganizationId) ?? null,
    [organizations, activeOrganizationId],
  );

  const value = useMemo<TenantContextValue>(
    () => ({
      user,
      organizations,
      activeOrganizationId,
      activeOrganization,
      isLoading,
      setActiveOrganizationId: setActiveOrganizationIdState,
      setAuthenticatedContext,
      refreshOrganizations,
    }),
    [
      user,
      organizations,
      activeOrganizationId,
      activeOrganization,
      isLoading,
      setAuthenticatedContext,
      refreshOrganizations,
    ],
  );

  return <TenantContext.Provider value={value}>{children}</TenantContext.Provider>;
}

export function useTenantContext(): TenantContextValue {
  return useContext(TenantContext);
}
