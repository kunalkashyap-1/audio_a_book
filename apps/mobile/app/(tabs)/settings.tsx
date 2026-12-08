import { useRouter } from "expo-router";
import Constants from "expo-constants";
import {
  ChevronRight,
  LogIn,
  LogOut,
  Sparkles,
  Upload,
  User,
} from "lucide-react-native";
import { Alert, Pressable, ScrollView, StyleSheet, Text, View } from "react-native";

import { useAuth } from "@/auth/AuthProvider";
import { Header } from "@/components/Header";
import { Screen } from "@/components/Screen";
import { colors, radius, spacing, type } from "@/theme/tokens";

export default function SettingsScreen() {
  const router = useRouter();
  const { user, authEnabled, logout } = useAuth();

  const signOut = () => {
    Alert.alert("Sign out?", "Downloaded audio stays on this device.", [
      { text: "Cancel", style: "cancel" },
      {
        text: "Sign out",
        style: "destructive",
        onPress: () => void logout(),
      },
    ]);
  };

  return (
    <Screen>
      <ScrollView contentContainerStyle={styles.content} showsVerticalScrollIndicator={false}>
        <Header status="Device and account" />
        <Text style={styles.eyebrow}>Settings</Text>
        <Text style={styles.hero}>Your app</Text>

        <View style={styles.card}>
          <View style={styles.cardTitle}>
            <User color={colors.mint400} size={18} />
            <Text style={styles.cardHeading}>Account</Text>
          </View>
          {user ? (
            <>
              <Text style={styles.primary}>{user.email}</Text>
              <Text style={styles.secondary}>
                {user.role === "admin" ? "Administrator" : "Listener"}
              </Text>
              <Pressable onPress={signOut} style={styles.rowButton} accessibilityRole="button">
                <LogOut color={colors.rose400} size={17} />
                <Text style={[styles.rowLabel, { color: colors.rose400 }]}>Sign out</Text>
                <ChevronRight color={colors.mist500} size={17} style={styles.chevron} />
              </Pressable>
              <Pressable
                onPress={() => router.push("/account")}
                style={styles.rowButton}
                accessibilityRole="button"
              >
                <Text style={styles.rowLabel}>Change password</Text>
                <ChevronRight color={colors.mist500} size={17} style={styles.chevron} />
              </Pressable>
            </>
          ) : (
            <>
              <Text style={styles.primary}>Listening as a guest</Text>
              <Text style={styles.secondary}>
                {authEnabled
                  ? "Sign in to sync your shelf, bookmarks and place across devices."
                  : "Accounts are turned off for this library. Your listening stays on this device."}
              </Text>
              {authEnabled ? (
                <Pressable
                  onPress={() => router.push("/login")}
                  style={styles.rowButton}
                  accessibilityRole="button"
                >
                  <LogIn color={colors.mint400} size={17} />
                  <Text style={styles.rowLabel}>Sign in or create an account</Text>
                  <ChevronRight color={colors.mist500} size={17} style={styles.chevron} />
                </Pressable>
              ) : null}
            </>
          )}
        </View>

        <View style={styles.card}>
          <View style={styles.cardTitle}>
            <Upload color={colors.mint400} size={18} />
            <Text style={styles.cardHeading}>Catalogue</Text>
          </View>
          <Pressable
            onPress={() => router.push(user ? "/upload" : "/login")}
            style={styles.rowButton}
            accessibilityRole="button"
          >
            <Text style={styles.rowLabel}>Upload a book</Text>
            <ChevronRight color={colors.mist500} size={17} style={styles.chevron} />
          </Pressable>
          <Text style={styles.secondary}>
            TXT, Markdown, HTML, EPUB, DOCX and text-based PDF. Pick the rights that apply
            to each book you upload.
          </Text>
        </View>

        <View style={styles.card}>
          <View style={styles.cardTitle}>
            <Sparkles color={colors.mint400} size={18} />
            <Text style={styles.cardHeading}>Narration AI</Text>
          </View>
          <Pressable
            onPress={() => (user ? router.push("/narration") : router.push("/login"))}
            style={styles.rowButton}
            accessibilityRole="button"
          >
            <Text style={styles.rowLabel}>Choose your narration AI</Text>
            <ChevronRight color={colors.mist500} size={17} style={styles.chevron} />
          </Pressable>
          <Text style={styles.secondary}>
            Use the shared model or connect your own provider for the books you add.
          </Text>
        </View>

        <View style={styles.card}>
          <View style={styles.cardTitle}>
            <Text style={styles.cardHeading}>Playback</Text>
          </View>
          <Text style={styles.secondary}>
            Background playback with lock-screen controls, speed, sleep timer, bookmarks and
            offline chapter downloads are available from the player and book pages.
          </Text>
        </View>

        <Text style={styles.version}>
          Open Audio Book · {Constants.expoConfig?.version ?? "0.1.0"}
        </Text>
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: {
    paddingBottom: spacing.xxl,
    gap: spacing.md,
  },
  eyebrow: {
    color: colors.mist400,
    fontSize: type.caption,
    fontWeight: "700",
    letterSpacing: 1.6,
    textTransform: "uppercase",
    marginTop: spacing.sm,
  },
  hero: {
    color: colors.mist100,
    fontSize: type.hero,
    fontWeight: "900",
    letterSpacing: -0.8,
    marginBottom: spacing.md,
  },
  card: {
    backgroundColor: colors.ink900,
    borderRadius: radius.lg,
    padding: spacing.lg,
    gap: spacing.sm,
  },
  cardTitle: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    marginBottom: spacing.xs,
  },
  cardHeading: {
    color: colors.mist100,
    fontSize: type.body,
    fontWeight: "800",
  },
  primary: {
    color: colors.mist100,
    fontSize: type.body,
    fontWeight: "700",
  },
  secondary: {
    color: colors.mist400,
    fontSize: type.small,
    lineHeight: 20,
  },
  error: {
    color: colors.rose400,
    fontSize: type.small,
    lineHeight: 20,
    fontWeight: "700",
  },
  rowButton: {
    flexDirection: "row",
    alignItems: "center",
    gap: spacing.sm,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: colors.ink800,
    paddingTop: spacing.md,
    marginTop: spacing.xs,
    minHeight: 44,
  },
  rowLabel: {
    color: colors.mist100,
    fontSize: type.small,
    fontWeight: "700",
    flex: 1,
  },
  chevron: {
    marginLeft: "auto",
  },
  version: {
    color: colors.mist500,
    fontSize: type.caption,
    textAlign: "center",
    marginTop: spacing.lg,
  },
});
