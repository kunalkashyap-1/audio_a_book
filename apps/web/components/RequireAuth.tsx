"use client";

/**
 * Spotify-style gate: nothing renders until the visitor is signed in. The only public
 * route is /login. If this instance has accounts disabled there is no way to sign in,
 * so we say so plainly instead of silently letting everything through. A session that
 * expires (and cannot be refreshed) drops `user`, which sends the visitor back to
 * /login. After the 15-minute access token expires the silent refresh keeps the session
 * going; once the absolute 24-hour session ends, a closed app returns to /login.
 */
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
import { useAuth } from "@/lib/auth";

export function RequireAuth({ children }: { children: React.ReactNode }) {
  const { user, ready, authEnabled } = useAuth();
  const pathname = usePathname();
  const router = useRouter();

  const isLogin = pathname?.startsWith("/login") ?? false;

  useEffect(() => {
    if (!ready || isLogin) return;
    if (!authEnabled) return;
    if (!user) router.replace(`/login?next=${encodeURIComponent(pathname || "/")}`);
  }, [ready, authEnabled, user, isLogin, pathname, router]);

  if (!ready) return <FullScreen message="Restoring session…" />;
  if (isLogin) return <>{children}</>;

  if (!authEnabled) {
    return (
      <FullScreen message="Accounts are disabled on this instance.">
        Nothing is available until sign-in is enabled. Set <code className="text-mist-200">AAB_JWT_SECRET</code> on the
        API to require login, then create an account.
      </FullScreen>
    );
  }

  if (!user) return <FullScreen message="Sign in to continue…" />;
  return <>{children}</>;
}

function FullScreen({ message, children }: { message: string; children?: React.ReactNode }) {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-3 bg-ink-950 px-6 text-center">
      <div className="h-10 w-10 animate-pulse rounded-full bg-mint-400/20" aria-hidden />
      <p className="text-sm text-mist-300">{message}</p>
      {children && <p className="max-w-md text-xs text-mist-500">{children}</p>}
    </div>
  );
}
