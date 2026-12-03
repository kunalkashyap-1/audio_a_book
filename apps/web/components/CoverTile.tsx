"use client";

import { useState } from "react";
import { coverGradient, coverInitial, hueFor } from "@/lib/cover";

type Props = {
  /** Seed for the deterministic gradient — usually the book title. */
  seed: string;
  /**
   * Optional real cover image. When it fails to load, the generative gradient and
   * initial are shown instead, so a missing/broken cover never leaves a hole.
   */
  src?: string | null;
  /**
   * Fixed pixel size (square). Omit to let the caller size it via className
   * (e.g. `aspect-square w-full`); font size then comes from a text-* class.
   */
  size?: number;
  className?: string;
  ariaHidden?: boolean;
};

/** Cover art tile: a real image when available, else a gradient + the title initial. */
export function CoverTile({ seed, src, size, className = "", ariaHidden = true }: Props) {
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  const hue = hueFor(seed);
  const showImage = Boolean(src) && failedSrc !== src;
  const style =
    size != null
      ? {
          width: size,
          height: size,
          fontSize: Math.max(12, Math.round(size * 0.44)),
        }
      : undefined;
  return (
    <div
      className={`cover-tile ${className}`}
      style={{
        ...style,
        background: coverGradient(seed),
      }}
      aria-hidden={ariaHidden}
      data-hue={hue}
    >
      {showImage ? (
        // Plain <img>: covers are local (/media/books/…) or a remote catalogue URL with
        // unknown intrinsic size, and no Next image optimisation is needed for either.
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={src ?? ""}
          alt=""
          loading="lazy"
          decoding="async"
          className="absolute inset-0 h-full w-full object-cover"
          onError={() => setFailedSrc(src ?? null)}
        />
      ) : (
        coverInitial(seed)
      )}
    </div>
  );
}
