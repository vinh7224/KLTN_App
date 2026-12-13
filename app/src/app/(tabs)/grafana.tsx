import React, { useState } from "react";
import { useFocusEffect } from "expo-router";
import { View, Text, StyleSheet, Pressable, Platform, Linking, ActivityIndicator } from "react-native";
import { WebView } from "react-native-webview";
import { useAppTheme } from "@/lib/theme-context";
import { SystemHeader } from "@/components/ui/system-header";
import { getPhase8GrafanaUrl } from "@/utils/grafanaPhase8";

export default function GrafanaScreen() {
  const { colors, resolvedTheme } = useAppTheme();
  const [grafanaUrl, setGrafanaUrl] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [grafanaError, setGrafanaError] = useState<string | null>(null);

  useFocusEffect(React.useCallback(() => {
    let active = true;
    setGrafanaUrl(null);
    setGrafanaError(null);
    getPhase8GrafanaUrl(resolvedTheme).then((url) => {
      if (active) setGrafanaUrl(url);
    }).catch((error: unknown) => {
      if (active) setGrafanaError(error instanceof Error ? error.message : String(error));
    });
    return () => { active = false; };
  }, [resolvedTheme, reloadKey]));

  const openExternal = () => {
    if (!grafanaUrl) return;
    if (Platform.OS === "web" && typeof window !== "undefined") {
      window.open(grafanaUrl, "_blank", "noopener,noreferrer");
    } else {
      Linking.openURL(grafanaUrl).catch(() => {});
    }
  };

  return (
    <View style={[styles.screen, { backgroundColor: colors.background }]}>
      <SystemHeader
        title="Grafana Dashboard"
        subtitle="Giám sát đồng bộ trực tiếp từ SQLite WAL (chu kỳ 5s)"
      />

      <View style={[styles.toolbar, { backgroundColor: colors.surface, borderBottomColor: colors.border }]}>
        <Text style={[styles.urlText, { color: colors.textSecondary }]} numberOfLines={1}>
          {grafanaUrl ?? "Đang tải cấu hình..."}
        </Text>
        <View style={styles.toolbarActions}>
          <Pressable
            style={[styles.btn, { borderColor: colors.border, backgroundColor: colors.surfaceSubtle }]}
            onPress={() => setReloadKey((k) => k + 1)}
          >
            <Text style={[styles.btnText, { color: colors.text }]}>Làm mới</Text>
          </Pressable>
          <Pressable
            style={[styles.btn, { borderColor: colors.accent, backgroundColor: colors.surfaceSubtle }]}
            onPress={openExternal}
          >
            <Text style={[styles.btnText, { color: colors.accent }]}>Mở trình duyệt</Text>
          </Pressable>
        </View>
      </View>

      <View style={styles.viewerContainer}>
        {grafanaError ? (
          <View style={styles.center}>
            <Text style={[styles.loadingText, { color: colors.textSecondary }]}>
              {grafanaError}
            </Text>
            <Text style={[styles.loadingText, { color: colors.textSecondary }]}>
              Kiểm tra backend Phase 8, rồi bấm Làm mới.
            </Text>
          </View>
        ) : !grafanaUrl ? (
          <View style={styles.center}>
            <ActivityIndicator size="small" color={colors.accent} />
          </View>
        ) : Platform.OS === "web" ? (
          <iframe
            key={reloadKey}
            src={grafanaUrl}
            title="KLTN Grafana Dashboard"
            style={{ width: "100%", height: "100%", border: "none" }}
          />
        ) : (
          <WebView
            key={reloadKey}
            source={{ uri: grafanaUrl }}
            style={styles.webview}
            startInLoadingState
            renderLoading={() => (
              <View style={styles.center}>
                <ActivityIndicator size="small" color={colors.accent} />
                <Text style={[styles.loadingText, { color: colors.textSecondary }]}>
                  Đang tải Grafana Dashboard...
                </Text>
              </View>
            )}
          />
        )}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  toolbar: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderBottomWidth: StyleSheet.hairlineWidth,
    gap: 10,
  },
  urlText: {
    fontSize: 11,
    flex: 1,
  },
  toolbarActions: {
    flexDirection: "row",
    gap: 8,
  },
  btn: {
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 6,
    borderWidth: 1,
    ...(Platform.OS === "web" ? ({ cursor: "pointer" } as any) : {}),
  },
  btnText: {
    fontSize: 12,
    fontWeight: "500",
  },
  viewerContainer: {
    flex: 1,
  },
  webview: {
    flex: 1,
  },
  center: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    gap: 8,
  },
  loadingText: {
    fontSize: 12,
  },
});
