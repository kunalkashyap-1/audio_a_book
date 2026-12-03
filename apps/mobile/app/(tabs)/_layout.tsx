import { Tabs } from "expo-router";
import { Home, Library, Settings } from "lucide-react-native";
import { StyleSheet, View } from "react-native";

import { MiniPlayer } from "@/components/MiniPlayer";
import { colors } from "@/theme/tokens";

export default function TabsLayout() {
  return (
    <View style={styles.root}>
      <Tabs
        screenOptions={{
          headerShown: false,
          tabBarActiveTintColor: colors.mist100,
          tabBarInactiveTintColor: colors.mist500,
          tabBarStyle: {
            backgroundColor: colors.ink900,
            borderTopColor: colors.ink800,
            height: 64,
            paddingTop: 6,
          },
          tabBarLabelStyle: {
            fontSize: 11,
            fontWeight: "700",
          },
          sceneStyle: { backgroundColor: colors.ink950 },
        }}
      >
        <Tabs.Screen
          name="index"
          options={{
            title: "Home",
            tabBarIcon: ({ color, size }) => <Home color={color} size={size} />,
          }}
        />
        <Tabs.Screen
          name="library"
          options={{
            title: "Library",
            tabBarIcon: ({ color, size }) => <Library color={color} size={size} />,
          }}
        />
        <Tabs.Screen
          name="settings"
          options={{
            title: "Settings",
            tabBarIcon: ({ color, size }) => <Settings color={color} size={size} />,
          }}
        />
      </Tabs>
      <MiniPlayer />
    </View>
  );
}

const styles = StyleSheet.create({
  root: {
    flex: 1,
    backgroundColor: colors.ink950,
  },
});
