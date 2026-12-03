import { type ReactNode } from "react";
import { StyleSheet, Text, View } from "react-native";

import { colors, spacing, type } from "@/theme/tokens";
import { CoverTile } from "./CoverTile";

type Props = {
  status?: string;
  right?: ReactNode;
};

export function Header({ status, right }: Props) {
  return (
    <View style={styles.header}>
      <View style={styles.brand}>
        <CoverTile seed="Open Audio Book" size={30} />
        <View style={styles.brandText}>
          <Text style={styles.title} numberOfLines={1}>
            Open Audio Book
          </Text>
          <Text style={styles.status} numberOfLines={1}>
            {status || "local library"}
          </Text>
        </View>
      </View>
      {right}
    </View>
  );
}

const styles = StyleSheet.create({
  header: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: spacing.lg,
    paddingTop: spacing.sm,
    paddingBottom: spacing.md,
    gap: spacing.md,
  },
  brand: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    flex: 1,
  },
  brandText: {
    flex: 1,
  },
  title: {
    color: colors.mist100,
    fontSize: 17,
    fontWeight: "800",
    letterSpacing: -0.3,
  },
  status: {
    color: colors.mist500,
    fontSize: type.caption,
    marginTop: 1,
  },
});
