"use client";

/**
 * Browser auth state. The refresh cookie is HttpOnly, so on mount we exchange it for a
 * short-lived access token held in memory (never localStorage). When accounts are disabled
 * the API answers 403 auth_disabled and the app stays in single-operator mode.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { Credentials, UserOut } from "@aab/contracts";
import { ApiError, api, onAuthExpired, refreshOnce, setAccessToken, setSessionPossible } from "./api";

type AuthValue = {
  user: UserOut | null;
  /** True once the initial refresh attempt has finished. */
  ready: boolean;
  /** False when this instance has no AAB_JWT_SECRET configured. */
  authEnabled: boolean;
  login: (credentials: Credentials) => Promise<void>;
  register: (credentials: Credentials & { display_name?: string }) => Promise<void>;
  /** Update the only profile field; the cached user is refreshed on success. */
  updateProfile: (payload: { display_name: string | null }) => Promise<void>;
  logout: () => Promise<void>;
  /** Mark the introductory guide seen; the server remembers it per account. */
  completeOnboarding: () => Promise<void>;
};

const AuthContext = createContext<AuthValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = useState<UserOut | null>(null);
  const [ready, setReady] = useState(false);
  const [authEnabled, setAuthEnabled] = useState(true);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        // One cheap 200 tells us whether a refresh is even worth attempting: the
        // refresh cookie is HttpOnly, so an anonymous visit must not guess.
        const status = await api.authStatus();
        if (cancelled) return;
        setAuthEnabled(status.accounts_enabled);
        if (!status.accounts_enabled || !status.signed_in) return;
        setSessionPossible(true);
        const pair = await refreshOnce();
        if (cancelled) return;
        setAccessToken(pair.access_token);
        setUser(pair.user);
      } catch (error) {
        if (error instanceof ApiError && error.code === "auth_disabled") {
          if (!cancelled) setAuthEnabled(false);
        }
        // No session (401) is a normal anonymous visit — stay signed out.
      } finally {
        if (!cancelled) setReady(true);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const login = useCallback(async (credentials: Credentials) => {
    const pair = await api.login(credentials);
    setAccessToken(pair.access_token);
    setSessionPossible(true);
    setUser(pair.user);
  }, []);

  const register = useCallback(async (credentials: Credentials & { display_name?: string }) => {
    const pair = await api.register(credentials);
    setAccessToken(pair.access_token);
    setSessionPossible(true);
    setUser(pair.user);
  }, []);

  const updateProfile = useCallback(async (payload: { display_name: string | null }) => {
    setUser(await api.updateProfile(payload));
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      setAccessToken(null);
      setSessionPossible(false);
      setUser(null);
    }
  }, []);

  const completeOnboarding = useCallback(async () => {
    const updated = await api.completeOnboarding();
    setUser(updated);
  }, []);

  // A token that expires (and cannot be refreshed) signs the user out.
  useEffect(() => onAuthExpired(() => {
    setAccessToken(null);
    setUser(null);
  }), []);

  const value = useMemo<AuthValue>(
    () => ({ user, ready, authEnabled, login, register, updateProfile, logout,
             completeOnboarding }),
    [user, ready, authEnabled, login, register, updateProfile, logout,
     completeOnboarding],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}
