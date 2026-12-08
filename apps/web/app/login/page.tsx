"use client";

import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { useAuth } from "@/lib/auth";
import { messageOf } from "@/lib/api";
import { CoverTile } from "@/components/CoverTile";

type Mode = "login" | "register";

export default function LoginPage() {
  const router = useRouter();
  const { user, ready, authEnabled, login, register } = useAuth();
  const [mode, setMode] = useState<Mode>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  // Where to land after signing in (only same-origin paths are honoured).
  const [next, setNext] = useState("/library");
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const requested = params.get("next");
    if (requested && requested.startsWith("/") && !requested.startsWith("//")) {
      setNext(requested);
    }
    if (params.get("changed") === "1") {
      setNotice("Password changed. Sign in again with your new password.");
    }
  }, []);

  // Already signed in? Skip the form.
  useEffect(() => {
    if (ready && user) router.replace(next);
  }, [ready, user, next, router]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      if (mode === "login") await login({ email, password });
      else await register({
        email,
        password,
        display_name: displayName.trim() || undefined,
      });
      router.replace(next);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main
      className="hero-tint flex min-h-screen items-center justify-center p-4 sm:p-6"
      style={{ "--hero-hue": 142 } as React.CSSProperties}
    >
      <div className="w-full max-w-sm">
        <Link href="/" className="mb-6 flex items-center justify-center gap-2.5">
          <CoverTile seed="Open Audio Book" size={36} className="rounded-md" />
          <span className="text-lg font-bold tracking-tight">Open Audio Book</span>
        </Link>

        <div className="panel p-6">
          <div className="mb-5">
            <h1 className="text-xl font-semibold">
              {mode === "login" ? "Sign in" : "Create your account"}
            </h1>
            <p className="mt-1 text-xs text-mist-400">
              {mode === "login"
                ? "Your shelf, bookmarks and listening position follow you across devices."
                : "Accounts keep your uploads private and remember where you stopped listening."}
            </p>
          </div>

          {!ready ? (
            <p className="text-sm text-mist-400">Opening your account…</p>
          ) : !authEnabled ? (
            <div className="space-y-3 text-sm text-mist-300">
              <p>
                Accounts are turned off for this library, so there is nothing to sign in to.
              </p>
              <Link href="/" className="link inline-flex items-center gap-1">
                Back to the catalogue
                <ArrowRight className="h-3 w-3" aria-hidden />
              </Link>
            </div>
          ) : (
            <form onSubmit={submit} className="grid gap-3">
              <label className="grid gap-1 text-xs text-mist-400">
                Email
                <input
                  className="field"
                  type="email"
                  autoComplete="email"
                  required
                  autoFocus
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                />
              </label>
              {mode === "register" && (
                <label className="grid gap-1 text-xs text-mist-400">
                  Your name (optional)
                  <input
                    className="field"
                    autoComplete="name"
                    maxLength={120}
                    value={displayName}
                    onChange={(event) => setDisplayName(event.target.value)}
                  />
                </label>
              )}
              <label className="grid gap-1 text-xs text-mist-400">
                Password
                <input
                  className="field"
                  type="password"
                  autoComplete={mode === "login" ? "current-password" : "new-password"}
                  required
                  minLength={mode === "register" ? 12 : undefined}
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                />
              </label>
              {mode === "register" && (
                <p className="text-xs text-mist-400">Use at least 12 characters.</p>
              )}

              {error && <p className="text-xs text-rose-400">{error}</p>}
              {notice && <p className="text-xs text-mint-400">{notice}</p>}

              <button type="submit" className="btn mt-1" disabled={busy}>
                {busy ? "Working…" : mode === "login" ? "Sign in" : "Create account"}
              </button>
            </form>
          )}

          {authEnabled && ready && (
            <p className="mt-4 text-center text-xs text-mist-400">
              {mode === "login" ? "New here?" : "Already have an account?"}{" "}
              <button
                type="button"
                className="link"
                onClick={() => {
                  setMode(mode === "login" ? "register" : "login");
                  setError("");
                }}
              >
                {mode === "login" ? "Create an account" : "Sign in"}
              </button>
            </p>
          )}
        </div>

        <p className="mt-4 text-center text-xs text-mist-500">
          Your library, bookmarks and listening position follow you across devices.
        </p>
      </div>
    </main>
  );
}
