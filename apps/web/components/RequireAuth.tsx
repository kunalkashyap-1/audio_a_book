"use client";

/**
 * Spotify-style gate: nothing renders until the visitor is signed in. The only public
 * route is /login. When this instance has accounts disabled, requests run without a
 * session, so the catalogue stays available in single-user mode. A session that expires
 * (and cannot be refreshed) drops `user`, which sends the visitor back to /login.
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

  if (!ready) return <FullScreen message="Opening your library…" />;
  if (isLogin) return <>{children}</>;
  if (!authEnabled) return <>{children}</>;
  if (!user) return <FullScreen message="Sign in to continue…" />;
  return <>{children}</>;
}

function FullScreen({ message }: { message: string }) {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-3 bg-ink-950 px-6 text-center">
      <div className="h-10 w-10 animate-pulse rounded-full bg-mint-400/20" aria-hidden />
      <p className="text-sm text-mist-300">{message}</p>
    </div>
  );
}
