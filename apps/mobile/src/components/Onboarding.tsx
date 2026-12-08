import { BookOpen, Headphones, Settings, Sparkles } from "lucide-react-native";
import { useState } from "react";
import {
  ActivityIndicator,
  Modal,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";

import { messageOf } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { colors, radius, spacing, type } from "@/theme/tokens";

const STEPS = [
  {
    icon: BookOpen,
    title: "Find something to listen to",
    body: "Browse the catalogue or upload a book. Your shelf, listening place and bookmarks stay private to your account.",
  },
  {
    icon: Headphones,
    title: "Listen your way",
    body: "Your place, speed and sleep timer stay with you, and your library follows you across devices.",
  },
  {
    icon: Sparkles,
    title: "Make it sound right",
    body: "Books are read with a full cast. Prepare every chapter at once, or start with the one you want to hear now.",
  },
  {
    icon: Settings,
    title: "Make it yours",
    body: "Settings is where you choose your narration provider and manage your account.",
  },
] as const;

/** One-time introduction, remembered by the account rather than by this device. */
export function Onboarding() {
  const { user, completeOnboarding } = useAuth();
  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const visible = Boolean(user && !user.onboarding_complete);
  const current = STEPS[step] ?? STEPS[0]!;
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
    <Modal visible={visible} transparent animationType="fade" statusBarTranslucent>
      <View style={styles.backdrop}>
        <View style={styles.card} accessibilityViewIsModal>
          <View style={styles.badge}>
            <Icon color={colors.mint400} size={22} />
          </View>
          <Text style={styles.eyebrow}>Welcome</Text>
          <Text style={styles.title}>{current.title}</Text>
          <Text style={styles.body}>{current.body}</Text>

          <View style={styles.dots}>
            {STEPS.map((item, index) => (
              <View
                key={item.title}
                style={[styles.dot, index === step && styles.dotActive]}
              />
            ))}
          </View>

          {error ? <Text style={styles.error}>{error}</Text> : null}

          <View style={styles.actions}>
            <Pressable
              onPress={() => setStep((value) => Math.max(0, value - 1))}
              disabled={step === 0 || busy}
              style={[styles.back, (step === 0 || busy) && styles.disabled]}
              accessibilityRole="button"
            >
              <Text style={styles.backText}>Back</Text>
            </Pressable>
            <Pressable
              onPress={() => (last ? void finish() : setStep((value) => value + 1))}
              disabled={busy}
              style={[styles.next, busy && styles.disabled]}
              accessibilityRole="button"
            >
              {busy ? (
                <ActivityIndicator color={colors.ink950} />
              ) : (
                <Text style={styles.nextText}>{last ? "Start listening" : "Next"}</Text>
              )}
            </Pressable>
          </View>
        </View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  backdrop: {
    flex: 1,
    backgroundColor: "rgba(0, 0, 0, 0.78)",
    alignItems: "center",
    justifyContent: "center",
    padding: spacing.lg,
  },
  card: {
    width: "100%",
    maxWidth: 420,
    backgroundColor: colors.ink900,
    borderRadius: radius.xl,
    padding: spacing.xl,
  },
  badge: {
    width: 48,
    height: 48,
    borderRadius: 24,
    backgroundColor: "rgba(30, 215, 96, 0.14)",
    alignItems: "center",
    justifyContent: "center",
  },
  eyebrow: {
    color: colors.mint400,
    fontSize: type.caption,
    fontWeight: "800",
    letterSpacing: 1.6,
    textTransform: "uppercase",
    marginTop: spacing.lg,
  },
  title: {
    color: colors.mist100,
    fontSize: type.hero,
    fontWeight: "900",
    letterSpacing: -0.7,
    marginTop: spacing.xs,
  },
  body: {
    color: colors.mist300,
    fontSize: type.body,
    lineHeight: 22,
    marginTop: spacing.sm,
  },
  dots: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    marginTop: spacing.lg,
  },
  dot: {
    width: 6,
    height: 6,
    borderRadius: 3,
    backgroundColor: colors.ink700,
  },
  dotActive: {
    width: 24,
    backgroundColor: colors.mint400,
  },
  error: {
    color: colors.rose400,
    fontSize: type.small,
    lineHeight: 19,
    marginTop: spacing.md,
  },
  actions: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    gap: spacing.md,
    marginTop: spacing.xl,
  },
  back: {
    paddingHorizontal: spacing.md,
    paddingVertical: spacing.sm,
    borderRadius: radius.pill,
  },
  backText: {
    color: colors.mist400,
    fontSize: type.small,
    fontWeight: "700",
  },
  next: {
    minWidth: 120,
    minHeight: 44,
    paddingHorizontal: spacing.lg,
    borderRadius: radius.pill,
    backgroundColor: colors.mint400,
    alignItems: "center",
    justifyContent: "center",
  },
  nextText: {
    color: colors.ink950,
    fontSize: type.body,
    fontWeight: "800",
  },
  disabled: {
    opacity: 0.5,
  },
});
