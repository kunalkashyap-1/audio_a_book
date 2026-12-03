"use client";

import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { CoverTile } from "@/components/CoverTile";
import { api, messageOf } from "@/lib/api";
import { useAuth } from "@/lib/auth";

export default function AccountPage() {
  const router = useRouter();
  const { user, ready, authEnabled, logout } = useAuth();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [exporting, setExporting] = useState(false);

  useEffect(() => {
    if (ready && (!user || !authEnabled)) router.replace("/login");
  }, [ready, user, authEnabled, router]);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setError("");
    if (newPassword !== confirmPassword) {
      setError("The new passwords do not match.");
      return;
    }
    setBusy(true);
    try {
      await api.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      });
      // Every refresh session is revoked, so sign this browser out as well and let the
      // login screen explain what happened.
      await logout().catch(() => {});
      router.replace("/login?changed=1");
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  const downloadExport = async () => {
    setError("");
    setExporting(true);
    try {
      const payload = await api.exportAccount();
      const blob = new Blob([JSON.stringify(payload, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "open-audio-book-account.json";
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setExporting(false);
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
          <Link
            href="/"
            className="mb-4 inline-flex items-center gap-1 text-xs text-mist-400 hover:text-mist-100"
          >
            <ArrowLeft className="h-3 w-3" aria-hidden />
            Back to the catalogue
          </Link>
          <h1 className="text-xl font-semibold">Account</h1>
          <p className="mt-1 text-xs text-mist-400">
            Signed in as <span className="text-mist-300">{user?.email ?? "…"}</span>. Changing
            your password signs out every device.
          </p>

          {!ready ? (
            <p className="mt-5 text-sm text-mist-400">Checking session…</p>
          ) : (
            <form onSubmit={submit} className="mt-5 grid gap-3">
              <label className="grid gap-1 text-xs text-mist-400">
                Current password
                <input
                  className="field"
                  type="password"
                  autoComplete="current-password"
                  required
                  value={currentPassword}
                  onChange={(event) => setCurrentPassword(event.target.value)}
                />
              </label>
              <label className="grid gap-1 text-xs text-mist-400">
                New password
                <input
                  className="field"
                  type="password"
                  autoComplete="new-password"
                  required
                  minLength={12}
                  value={newPassword}
                  onChange={(event) => setNewPassword(event.target.value)}
                />
              </label>
              <label className="grid gap-1 text-xs text-mist-400">
                Confirm new password
                <input
                  className="field"
                  type="password"
                  autoComplete="new-password"
                  required
                  minLength={12}
                  value={confirmPassword}
                  onChange={(event) => setConfirmPassword(event.target.value)}
                />
              </label>
              <p className="text-xs text-mist-400">Use at least 12 characters.</p>

              {error && <p className="text-xs text-rose-400">{error}</p>}

              <button type="submit" className="btn mt-1" disabled={busy}>
                {busy ? "Changing…" : "Change password"}
              </button>
            </form>
          )}

          {ready && user ? (
            <div className="mt-5 border-t border-ink-800 pt-4">
              <p className="text-xs text-mist-400">
                Download a JSON copy of your account, shelf, progress and bookmarks.
              </p>
              <button
                type="button"
                className="btn-ghost mt-2 w-full !text-xs"
                onClick={() => void downloadExport()}
                disabled={exporting}
              >
                {exporting ? "Preparing…" : "Download my data"}
              </button>
            </div>
          ) : null}
        </div>
      </div>
    </main>
  );
}
