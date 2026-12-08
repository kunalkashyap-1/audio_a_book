import "react-native-gesture-handler";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Stack } from "expo-router";
import { StatusBar } from "expo-status-bar";
import { useState } from "react";
import { StyleSheet } from "react-native";
import { GestureHandlerRootView } from "react-native-gesture-handler";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { AuthProvider } from "@/auth/AuthProvider";
import { Onboarding } from "@/components/Onboarding";
import { useLiveEvents } from "@/lib/live";
import { PlaybackProvider } from "@/playback/PlaybackProvider";
import { colors } from "@/theme/tokens";

/** Keeps every screen fresh while the app is open (see `useLiveEvents`). */
function LiveUpdates() {
  useLiveEvents();
  return null;
}

export default function RootLayout() {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: 1,
            staleTime: 30_000,
            refetchOnWindowFocus: false,
          },
        },
      }),
  );

  return (
    <GestureHandlerRootView style={styles.root}>
      <SafeAreaProvider>
        <QueryClientProvider client={queryClient}>
          <AuthProvider>
            <PlaybackProvider>
              <StatusBar style="light" />
              <Stack
                screenOptions={{
                  headerShown: false,
                  contentStyle: { backgroundColor: colors.ink950 },
                }}
              >
                <Stack.Screen name="(tabs)" />
                <Stack.Screen name="login" options={{ presentation: "modal" }} />
                <Stack.Screen name="book/[id]" />
                <Stack.Screen name="upload" options={{ presentation: "modal" }} />
                <Stack.Screen name="player" options={{ presentation: "modal" }} />
                <Stack.Screen name="narration" options={{ presentation: "modal" }} />
              </Stack>
              <Onboarding />
              <LiveUpdates />
            </PlaybackProvider>
          </AuthProvider>
        </QueryClientProvider>
      </SafeAreaProvider>
    </GestureHandlerRootView>
  );
}

const styles = StyleSheet.create({
  root: {
    flex: 1,
    backgroundColor: colors.ink950,
  },
});
