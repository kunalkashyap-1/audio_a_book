import type { Metadata, Viewport } from "next";
import { AuthProvider } from "@/lib/auth";
import { Onboarding } from "@/components/Onboarding";
import { RequireAuth } from "@/components/RequireAuth";
import "./globals.css";

export const metadata: Metadata = {
  title: "Open Audio Book",
  description:
    "Multi-character audiobooks from public-domain texts and your own uploads.",
};

export const viewport: Viewport = {
  themeColor: "#121212",
  width: "device-width",
  initialScale: 1,
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-ink-950">
        <AuthProvider>
          <RequireAuth>{children}</RequireAuth>
          <Onboarding />
        </AuthProvider>
      </body>
    </html>
  );
}
