/** Design tokens mirrored from the web app's Tailwind theme. */
export const colors = {
  ink950: "#121212",
  ink900: "#181818",
  ink850: "#1f1f1f",
  ink800: "#282828",
  ink700: "#333333",
  mist100: "#ffffff",
  mist300: "#b3b3b3",
  mist400: "#a7a7a7",
  mist500: "#6a6a6a",
  mint300: "#1ed760",
  mint400: "#1db954",
  mint900: "#0f4f24",
  gold400: "#ffc862",
  rose400: "#f15e6c",
  amber400: "#ffa42b",
  amber200: "#ffd58a",
} as const;

export const radius = {
  sm: 6,
  md: 8,
  lg: 12,
  xl: 16,
  pill: 999,
} as const;

export const spacing = {
  xs: 4,
  sm: 8,
  md: 12,
  lg: 16,
  xl: 24,
  xxl: 32,
} as const;

export const type = {
  hero: 28,
  title: 20,
  section: 18,
  body: 15,
  small: 13,
  caption: 11,
} as const;

export const hitSlop = { top: 8, bottom: 8, left: 8, right: 8 } as const;
