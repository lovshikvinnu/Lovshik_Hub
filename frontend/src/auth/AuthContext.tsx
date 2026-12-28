import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { configureApiClient } from "../api/client";
import { authApi } from "../api/endpoints";
import type { AuthSession, AuthUser } from "../api/types";

export type AuthStatus = "loading" | "authenticated" | "unauthenticated";

interface AuthContextValue {
  status: AuthStatus;
  user: AuthUser | null;
  session: AuthSession | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshSession: () => Promise<boolean>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<AuthStatus>("loading");
  const [user, setUser] = useState<AuthUser | null>(null);
  const [session, setSession] = useState<AuthSession | null>(null);
  // Stored strictly in memory (React ref); never persisted in Web Storage or parsed from cookies.
  const csrfTokenRef = useRef<string | null>(null);

  const clearAuth = useCallback(() => {
    csrfTokenRef.current = null;
    setUser(null);
    setSession(null);
    setStatus("unauthenticated");
    queryClient.clear();
  }, [queryClient]);

  const refreshSession = useCallback(async (): Promise<boolean> => {
    try {
      const data = await authApi.me();
      csrfTokenRef.current = data.csrf_token;
      setUser(data.user);
      setSession(data.session);
      setStatus("authenticated");
      return true;
    } catch {
      clearAuth();
      return false;
    }
  }, [clearAuth]);

  useEffect(() => {
    configureApiClient({
      getCsrfToken: () => csrfTokenRef.current,
      onUnauthorized: clearAuth,
      onCsrfMismatch: refreshSession,
    });
  }, [clearAuth, refreshSession]);

  useEffect(() => {
    void refreshSession();
  }, [refreshSession]);

  const login = useCallback(
    async (username: string, password: string) => {
      const res = await authApi.login(username, password);
      csrfTokenRef.current = res.csrf_token;
      setUser(res.user);
      setStatus("authenticated");
      // Hydrate session metadata from /me to keep state uniform.
      try {
        const me = await authApi.me();
        csrfTokenRef.current = me.csrf_token;
        setUser(me.user);
        setSession(me.session);
      } catch {
        setSession(null);
      }
      queryClient.clear();
    },
    [queryClient],
  );

  const logout = useCallback(async () => {
    try {
      await authApi.logout();
    } finally {
      clearAuth();
    }
  }, [clearAuth]);

  const value = useMemo<AuthContextValue>(
    () => ({ status, user, session, login, logout, refreshSession }),
    [status, user, session, login, logout, refreshSession],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider.");
  }
  return ctx;
}
