import { StyleSheet, Text, View } from "react-native";

import { colors, radius, type } from "@/theme/tokens";

type Tone = "accent" | "gold" | "rose" | "grey";

const tones: Record<Tone, { background: string; color: string; border?: string }> = {
  accent: { background: colors.mint900, color: colors.mint300 },
  gold: { background: "rgba(255, 200, 98, 0.15)", color: colors.gold400 },
  rose: { background: "rgba(241, 94, 108, 0.15)", color: colors.rose400 },
  grey: { background: colors.ink700, color: colors.mist300 },
};

export function Badge({ label, tone = "grey" }: { label: string; tone?: Tone }) {
  const palette = tones[tone];
  return (
    <View style={[styles.badge, { backgroundColor: palette.background }]}>
      <Text style={[styles.text, { color: palette.color }]} numberOfLines={1}>
        {label}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  badge: {
    borderRadius: radius.pill,
    paddingHorizontal: 7,
    paddingVertical: 2,
    alignSelf: "flex-start",
  },
  text: {
    fontSize: type.caption,
    fontWeight: "600",
  },
});
