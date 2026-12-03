import { useRouter } from "expo-router";
import { ArrowLeft, Lock } from "lucide-react-native";
import { useState } from "react";
import {
  ActivityIndicator,
  Alert,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";

import { api, messageOf } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Screen } from "@/components/Screen";
import { colors, radius, spacing, type } from "@/theme/tokens";

export default function AccountScreen() {
  const router = useRouter();
  const { user, logout } = useAuth();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    setError("");
    if (newPassword !== confirmPassword) {
      setError("The new passwords do not match.");
      return;
    }
    if (newPassword.length < 12) {
      setError("Use at least 12 characters.");
      return;
    }
    setBusy(true);
    try {
      await api.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      });
      await logout().catch(() => {});
      Alert.alert(
        "Password changed",
        "Every device was signed out. Sign in again with your new password.",
        [{ text: "OK", onPress: () => router.replace("/login") }],
      );
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Screen>
      <KeyboardAvoidingView
        style={styles.flex}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <ScrollView contentContainerStyle={styles.content} keyboardShouldPersistTaps="handled">
          <Pressable
            onPress={() => (router.canGoBack() ? router.back() : router.replace("/"))}
            style={styles.back}
            accessibilityRole="button"
            accessibilityLabel="Go back"
            hitSlop={8}
          >
            <ArrowLeft color={colors.mist300} size={22} />
          </Pressable>

          <Text style={styles.eyebrow}>Account</Text>
          <Text style={styles.hero}>Change password</Text>
          <Text style={styles.subtitle}>
            {user?.email ? `Signed in as ${user.email}. ` : ""}
            Changing your password signs out every device, including this one.
          </Text>

          <View style={styles.field}>
            <Lock color={colors.mist500} size={17} />
            <TextInput
              value={currentPassword}
              onChangeText={setCurrentPassword}
              placeholder="Current password"
              placeholderTextColor={colors.mist500}
              secureTextEntry
              autoCapitalize="none"
              autoComplete="current-password"
              style={styles.input}
              accessibilityLabel="Current password"
            />
          </View>
          <View style={styles.field}>
            <Lock color={colors.mist500} size={17} />
            <TextInput
              value={newPassword}
              onChangeText={setNewPassword}
              placeholder="New password (12+ characters)"
              placeholderTextColor={colors.mist500}
              secureTextEntry
              autoCapitalize="none"
              autoComplete="new-password"
              style={styles.input}
              accessibilityLabel="New password"
            />
          </View>
          <View style={styles.field}>
            <Lock color={colors.mist500} size={17} />
            <TextInput
              value={confirmPassword}
              onChangeText={setConfirmPassword}
              placeholder="Confirm new password"
              placeholderTextColor={colors.mist500}
              secureTextEntry
              autoCapitalize="none"
              autoComplete="new-password"
              style={styles.input}
              accessibilityLabel="Confirm new password"
            />
          </View>

          {error ? <Text style={styles.error}>{error}</Text> : null}

          <Pressable
            onPress={() => void submit()}
            style={[styles.submit, busy && styles.submitDisabled]}
            disabled={busy}
            accessibilityRole="button"
          >
            {busy ? (
              <ActivityIndicator color={colors.ink950} />
            ) : (
              <Text style={styles.submitText}>Change password</Text>
            )}
          </Pressable>
        </ScrollView>
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  flex: { flex: 1 },
  content: {
    paddingTop: spacing.md,
    paddingBottom: spacing.xxl,
    gap: spacing.md,
  },
  back: {
    width: 40,
    height: 40,
    borderRadius: 20,
    backgroundColor: colors.ink900,
    alignItems: "center",
    justifyContent: "center",
    marginBottom: spacing.lg,
  },
  eyebrow: {
    color: colors.mint400,
    fontSize: type.caption,
    fontWeight: "800",
    letterSpacing: 1.6,
    textTransform: "uppercase",
  },
  hero: {
    color: colors.mist100,
    fontSize: 30,
    fontWeight: "900",
    letterSpacing: -0.8,
  },
  subtitle: {
    color: colors.mist400,
    fontSize: type.small,
    lineHeight: 20,
    marginBottom: spacing.sm,
  },
  field: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    backgroundColor: colors.ink900,
    borderWidth: 1,
    borderColor: colors.ink800,
    borderRadius: radius.md,
    paddingHorizontal: spacing.md,
    height: 50,
  },
  input: {
    flex: 1,
    color: colors.mist100,
    fontSize: type.body,
    paddingVertical: 0,
  },
  error: {
    color: colors.rose400,
    fontSize: type.small,
    lineHeight: 19,
  },
  submit: {
    backgroundColor: colors.mint400,
    borderRadius: radius.pill,
    height: 50,
    alignItems: "center",
    justifyContent: "center",
    marginTop: spacing.sm,
  },
  submitDisabled: { opacity: 0.6 },
  submitText: {
    color: colors.ink950,
    fontSize: type.body,
    fontWeight: "800",
  },
});
