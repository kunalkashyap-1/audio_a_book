import { Image } from "expo-image";
import { LinearGradient } from "expo-linear-gradient";
import { StyleSheet, Text, View, type StyleProp, type ViewStyle } from "react-native";

import { coverGradient, coverInitial } from "@/lib/cover";
import { colors } from "@/theme/tokens";

type Props = {
  seed: string;
  src?: string | null;
  size?: number;
  style?: StyleProp<ViewStyle>;
};

export function CoverTile({ seed, src, size, style }: Props) {
  const radius = 6;
  const container: StyleProp<ViewStyle> = [
    styles.base,
    { borderRadius: radius },
    size ? { width: size, height: size } : styles.fluid,
    style,
  ];

  if (src) {
    return (
      <View style={container}>
        <Image
          source={{ uri: src }}
          style={StyleSheet.absoluteFill}
          contentFit="cover"
          transition={160}
          cachePolicy="memory-disk"
        />
      </View>
    );
  }

  return (
    <LinearGradient colors={coverGradient(seed)} style={container}>
      <Text style={[styles.initial, { fontSize: size ? size * 0.4 : 42 }]}>
        {coverInitial(seed)}
      </Text>
    </LinearGradient>
  );
}

const styles = StyleSheet.create({
  base: {
    overflow: "hidden",
    alignItems: "center",
    justifyContent: "center",
  },
  fluid: {
    width: "100%",
    aspectRatio: 1,
  },
  initial: {
    color: colors.mist100,
    fontWeight: "800",
  },
});
