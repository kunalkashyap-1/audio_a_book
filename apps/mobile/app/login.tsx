import { useRouter } from "expo-router";
import { ArrowLeft, Eye, EyeOff, Mail, Lock } from "lucide-react-native";
import { useState } from "react";
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";

import { ApiError, messageOf } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Screen } from "@/components/Screen";
import { colors, radius, spacing, type } from "@/theme/tokens";

type Mode = "login" | "register";

export default function LoginScreen() {
  const router = useRouter();
  const { login, register, authEnabled } = useAuth();
  const [mode, setMode] = useState<Mode>("login");
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    setError("");
    if (!email.trim() || !password) {
      setError("Enter an email and password.");
      return;
    }
    setBusy(true);
    try {
      if (mode === "login") await login({ email: email.trim(), password });
      else await register({
        email: email.trim(),
        password,
        display_name: displayName.trim() || undefined,
      });
      if (router.canGoBack()) router.back();
      else router.replace("/");
    } catch (err) {
      if (err instanceof ApiError && err.code === "auth_disabled") {
        setError("Accounts are disabled for this library.");
      } else {
        setError(messageOf(err));
      }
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

          <Text style={styles.eyebrow}>Open Audio Book</Text>
          <Text style={styles.hero}>{mode === "login" ? "Welcome back" : "Create an account"}</Text>
          <Text style={styles.subtitle}>
            {mode === "login"
              ? "Sign in to sync your shelf, bookmarks and listening place."
              : "Create an account to keep your shelf, bookmarks and listening place together."}
          </Text>

          {!authEnabled ? (
            <View style={styles.notice}>
              <Text style={styles.noticeText}>
                This library has accounts turned off. You can keep listening as a guest.
              </Text>
            </View>
          ) : null}

          <View style={styles.field}>
            <Mail color={colors.mist500} size={17} />
            <TextInput
              value={email}
              onChangeText={setEmail}
              placeholder="Email"
              placeholderTextColor={colors.mist500}
              autoCapitalize="none"
              autoComplete="email"
              keyboardType="email-address"
              style={styles.input}
              accessibilityLabel="Email"
            />
          </View>

          {mode === "register" ? (
            <View style={styles.field}>
              <TextInput
                value={displayName}
                onChangeText={setDisplayName}
                placeholder="Your name (optional)"
                placeholderTextColor={colors.mist500}
                autoComplete="name"
                maxLength={120}
                style={styles.input}
                accessibilityLabel="Your name"
              />
            </View>
          ) : null}

          <View style={styles.field}>
            <Lock color={colors.mist500} size={17} />
            <TextInput
              value={password}
              onChangeText={setPassword}
              placeholder="Password"
              placeholderTextColor={colors.mist500}
              secureTextEntry={!showPassword}
              autoCapitalize="none"
              autoComplete={mode === "login" ? "current-password" : "new-password"}
              style={styles.input}
              accessibilityLabel="Password"
            />
            <Pressable
              onPress={() => setShowPassword((value) => !value)}
              hitSlop={8}
              accessibilityRole="button"
              accessibilityLabel={showPassword ? "Hide password" : "Show password"}
            >
              {showPassword ? (
                <EyeOff color={colors.mist400} size={18} />
              ) : (
                <Eye color={colors.mist400} size={18} />
              )}
            </Pressable>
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
              <Text style={styles.submitText}>
                {mode === "login" ? "Sign in" : "Create account"}
              </Text>
            )}
          </Pressable>

          <Pressable
            onPress={() => {
              setError("");
              setMode((current) => (current === "login" ? "register" : "login"));
            }}
            style={styles.switchMode}
            accessibilityRole="button"
          >
            <Text style={styles.switchText}>
              {mode === "login"
                ? "New here? Create an account"
                : "Already have an account? Sign in"}
            </Text>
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
  notice: {
    backgroundColor: colors.ink900,
    borderRadius: radius.md,
    padding: spacing.md,
  },
  noticeText: {
    color: colors.amber200,
    fontSize: type.small,
    lineHeight: 19,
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
  submitDisabled: {
    opacity: 0.6,
  },
  submitText: {
    color: colors.ink950,
    fontSize: type.body,
    fontWeight: "800",
  },
  switchMode: {
    alignItems: "center",
    paddingVertical: spacing.md,
  },
  switchText: {
    color: colors.mint400,
    fontSize: type.small,
    fontWeight: "700",
  },
});
