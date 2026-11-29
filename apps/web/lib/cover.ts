/**
 * Deterministic generative "album art" for books. The API exposes no cover images,
 * so each title hashes to a stable hue and a two-stop gradient — the same Spotify-style
 * trick used for placeholder artwork.
 */

/** FNV-1a-ish hash → hue 0–359. */
export function hueFor(seed: string): number {
  let hash = 2166136261;
  for (let i = 0; i < seed.length; i++) {
    hash ^= seed.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return Math.abs(hash) % 360;
}

/** Two HSL stops: a saturated base and a deeper companion ~40° away. */
export function coverGradient(seed: string): string {
  const hue = hueFor(seed);
  return `linear-gradient(135deg, hsl(${hue} 62% 42%), hsl(${(hue + 40) % 360} 58% 26%))`;
}

export function coverInitial(seed: string): string {
  return (seed.trim()[0] || "♪").toUpperCase();
}
