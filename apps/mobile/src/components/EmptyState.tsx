import type { ComponentType } from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import type { LucideProps } from "lucide-react-native";

import { colors, radius, spacing, type } from "@/theme/tokens";

type Props = {
  icon: ComponentType<LucideProps>;
  title: string;
  body: string;
  action?: string;
  onAction?: () => void;
};

export function EmptyState({ icon: Icon, title, body, action, onAction }: Props) {
  return (
    <View style={styles.wrap}>
      <View style={styles.icon}>
        <Icon color={colors.mist400} size={28} />
      </View>
      <Text style={styles.title}>{title}</Text>
      <Text style={styles.body}>{body}</Text>
      {action && onAction ? (
        <Pressable onPress={onAction} style={styles.button} accessibilityRole="button">
          <Text style={styles.buttonText}>{action}</Text>
        </Pressable>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: {
    alignItems: "center",
    paddingHorizontal: spacing.xl,
    paddingVertical: 56,
    borderWidth: 1,
    borderStyle: "dashed",
    borderColor: colors.ink700,
    borderRadius: radius.xl,
    marginTop: spacing.lg,
  },
  icon: {
    width: 56,
    height: 56,
    borderRadius: 28,
    backgroundColor: colors.ink850,
    alignItems: "center",
    justifyContent: "center",
  },
  title: {
    color: colors.mist100,
    fontSize: type.section,
    fontWeight: "800",
    marginTop: spacing.lg,
  },
  body: {
    color: colors.mist400,
    fontSize: type.small,
    textAlign: "center",
    lineHeight: 20,
    marginTop: spacing.sm,
    maxWidth: 300,
  },
  button: {
    backgroundColor: colors.mint400,
    borderRadius: radius.pill,
    paddingHorizontal: 20,
    paddingVertical: 11,
    marginTop: spacing.lg,
  },
  buttonText: {
    color: colors.ink950,
    fontSize: type.small,
    fontWeight: "800",
  },
});
