/**
 * Dynamic Expo config.
 *
 * Static app metadata lives in app.json. The one release-critical value that must differ
 * between local development and a store build is Android cleartext HTTP:
 *
 *   - Play Store / EAS production builds must not permit plaintext traffic, so the API has
 *     to be HTTPS.
 *   - Development and internal preview builds talk to a local API over http://10.0.2.2:8000
 *     or a LAN address, so they need it enabled.
 *
 * `AAB_ALLOW_CLEARTEXT=0|1` overrides the default explicitly (use 0 for local release builds).
 */
const { expo } = require("./app.json");

const profile = process.env.EAS_BUILD_PROFILE || "";
const isProduction =
  profile === "production" || process.env.NODE_ENV === "production";

const allowCleartext = process.env.AAB_ALLOW_CLEARTEXT
  ? process.env.AAB_ALLOW_CLEARTEXT === "1"
  : !isProduction;

module.exports = ({ config }) => {
  const plugins = (config.plugins || []).map((plugin) => {
    if (!Array.isArray(plugin) || plugin[0] !== "expo-build-properties") {
      return plugin;
    }
    const options = plugin[1] || {};
    return [
      "expo-build-properties",
      {
        ...options,
        android: {
          ...(options.android || {}),
          usesCleartextTraffic: allowCleartext,
        },
      },
    ];
  });

  return {
    ...config,
    ...expo,
    plugins,
    extra: {
      ...(config.extra || {}),
      ...(expo.extra || {}),
      allowCleartext,
      buildProfile: profile || null,
    },
  };
};
