/** Deterministic cover art, matching apps/web/lib/cover.ts. */
export function hueFor(seed: string): number {
  let hash = 2166136261;
  for (let index = 0; index < seed.length; index += 1) {
    hash ^= seed.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return Math.abs(hash) % 360;
}

export function coverGradient(seed: string): [string, string] {
  const hue = hueFor(seed);
  return [`hsl(${hue}, 62%, 42%)`, `hsl(${(hue + 40) % 360}, 58%, 26%)`];
}

export function coverInitial(seed: string): string {
  return (seed.trim()[0] || "♪").toUpperCase();
}
