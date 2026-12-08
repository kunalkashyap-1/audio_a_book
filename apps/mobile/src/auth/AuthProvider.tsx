import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import type { Credentials, UserOut } from "@aab/contracts";

import {
  ApiError,
  api,
  loginMobile,
  logoutMobile,
  registerMobile,
  restoreSession,
  setSessionExpiredHandler,
} from "@/api/client";

type AuthValue = {
  user: UserOut | null;
  ready: boolean;
  authEnabled: boolean;
  login: (credentials: Credentials) => Promise<void>;
  register: (credentials: Credentials & { display_name?: string }) => Promise<void>;
  logout: () => Promise<void>;
  /** Mark the introductory guide seen; the server remembers it per account. */
  completeOnboarding: () => Promise<void>;
};

const AuthContext = createContext<AuthValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserOut | null>(null);
  const [ready, setReady] = useState(false);
  const [authEnabled, setAuthEnabled] = useState(true);

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        // The health payload tells us whether this instance has accounts enabled, even
        // when the device has no refresh token yet.
        const health = await api.health();
        if (active) setAuthEnabled(health.accounts_enabled);
        const restored = await restoreSession();
        if (active) setUser(restored);
      } catch (error) {
        if (active && error instanceof ApiError && error.code === "auth_disabled") {
          setAuthEnabled(false);
        }
      } finally {
        if (active) setReady(true);
      }
    })();
    return () => {
      active = false;
    };
  }, []);

  useEffect(
    () =>
      setSessionExpiredHandler(() => {
        setUser(null);
      }),
    [],
  );

  const login = useCallback(async (credentials: Credentials) => {
    const pair = await loginMobile(credentials);
    setUser(pair.user);
    setAuthEnabled(true);
  }, []);

  const register = useCallback(
    async (credentials: Credentials & { display_name?: string }) => {
      const pair = await registerMobile(credentials);
      setUser(pair.user);
      setAuthEnabled(true);
    },
    [],
  );

  const logout = useCallback(async () => {
    await logoutMobile();
    setUser(null);
  }, []);

  const completeOnboarding = useCallback(async () => {
    const updated = await api.completeOnboarding();
    setUser(updated);
  }, []);

  const value = useMemo<AuthValue>(
    () => ({ user, ready, authEnabled, login, register, logout, completeOnboarding }),
    [user, ready, authEnabled, login, register, logout, completeOnboarding],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}
