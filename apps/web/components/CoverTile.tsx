"use client";

import { coverGradient, coverInitial, hueFor } from "@/lib/cover";

type Props = {
  /** Seed for the deterministic gradient — usually the book title. */
  seed: string;
  /**
   * Fixed pixel size (square). Omit to let the caller size it via className
   * (e.g. `aspect-square w-full`); font size then comes from a text-* class.
   */
  size?: number;
  className?: string;
  ariaHidden?: boolean;
};

/** Generative cover tile: gradient derived from the title + its first letter. */
export function CoverTile({ seed, size, className = "", ariaHidden = true }: Props) {
  const hue = hueFor(seed);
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
      {coverInitial(seed)}
    </div>
  );
}
