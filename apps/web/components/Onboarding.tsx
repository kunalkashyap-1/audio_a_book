"use client";

import { usePathname } from "next/navigation";
import { useState } from "react";
import { ArrowRight, BookOpen, Headphones, Settings, Upload } from "lucide-react";
import { messageOf } from "@/lib/api";
import { useAuth } from "@/lib/auth";

const STEPS = [
  {
    icon: BookOpen,
    title: "Find something to listen to",
    body: "Browse the catalogue or upload a book. Your shelf, listening place and bookmarks stay private to your account.",
  },
  {
    icon: Headphones,
    title: "Listen your way",
    body: "Press play on any chapter. Your place, speed and sleep timer are remembered, and your library follows you across devices.",
  },
  {
    icon: Upload,
    title: "Make it sound right",
    body: "Books are read with a full cast. You can prepare all chapters at once, or start with the one you want to hear now.",
  },
  {
    icon: Settings,
    title: "Make it yours",
    body: "Open Settings to manage your narration provider, playback preferences and account.",
  },
];

/** One-time introduction, remembered by the account rather than by this browser. */
export function Onboarding() {
  const { user, completeOnboarding } = useAuth();
  const pathname = usePathname();
  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  if (!user || user.onboarding_complete) return null;
  if (pathname?.startsWith("/login")) return null;

  const current = STEPS[step];
  const last = step === STEPS.length - 1;
  const Icon = current.icon;

  const finish = async () => {
    setError("");
    setBusy(true);
    try {
      await completeOnboarding();
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 grid place-items-center bg-ink-950/80 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="onboarding-title"
    >
      <div className="panel w-full max-w-md p-6">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.18em] text-mint-400">
          <span className="grid h-10 w-10 place-items-center rounded-full bg-mint-400/15">
            <Icon className="h-5 w-5" aria-hidden />
          </span>
          Welcome
        </div>
        <h1 id="onboarding-title" className="mt-4 text-2xl font-black tracking-tight">
          {current.title}
        </h1>
        <p className="mt-2 text-sm leading-relaxed text-mist-300">{current.body}</p>

        <div className="mt-5 flex items-center gap-1.5" aria-hidden>
          {STEPS.map((item, index) => (
            <span
              key={item.title}
              className={`h-1.5 rounded-full transition-all ${
                index === step ? "w-6 bg-mint-400" : "w-1.5 bg-ink-700"
              }`}
            />
          ))}
        </div>

        {error && <p className="mt-4 text-xs text-rose-400">{error}</p>}

        <div className="mt-5 flex items-center justify-between gap-3">
          <button
            type="button"
            className="btn-ghost !px-3 !py-1.5 !text-xs"
            onClick={() => setStep((value) => Math.max(0, value - 1))}
            disabled={step === 0 || busy}
          >
            Back
          </button>
          <button
            type="button"
            className="btn !px-4 !py-2 !text-sm"
            onClick={() => (last ? void finish() : setStep((value) => value + 1))}
            disabled={busy}
          >
            {last ? (busy ? "Saving…" : "Start listening") : "Next"}
            {!last && <ArrowRight className="h-4 w-4" aria-hidden />}
          </button>
        </div>
      </div>
    </div>
  );
}
