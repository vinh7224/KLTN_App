import { store } from "@/lib/storage";
import { DEFAULT_SERVER } from "@/utils/serverHistory";

// Resolve the dashboard of the SAVED API server, never a hard-coded device UID.
// Only the public /health identity is used. Never put an API token in Grafana URLs.
export async function getPhase8GrafanaUrl(theme: string): Promise<string> {
  const raw = await store.get("server");
  const server = (raw || DEFAULT_SERVER).trim().replace(/\/+$/, "");
  const base = new URL(server);
  if (!['http:', 'https:'].includes(base.protocol) || base.username || base.password) {
    throw new Error("Địa chỉ API không hợp lệ.");
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(`${server}/health`, { signal: controller.signal });
    if (!response.ok) throw new Error(`Không đọc được /health: HTTP ${response.status}`);
    const health = await response.json();
    if (health.status !== "ok" ||
        typeof health.workspace_id !== "string" ||
        !/^[0-9a-f]{32}$/.test(health.workspace_id) ||
        !["simulation", "hardware", "review"].includes(health.profile)) {
      throw new Error("API không phải workspace Phase 8. Kiểm tra lại địa chỉ máy chủ đã lưu.");
    }
    const uid = `p8-${health.workspace_id.slice(0, 20)}`;
    const grafana = new URL(base.origin);
    grafana.port = "3000";
    grafana.pathname = `/d/${uid}`;
    // Review must retain its original historical forecast window, not today's time.
    const range = health.profile === "review" ? "" : "&from=now-24h&to=now%2B24h";
    grafana.search = `?kiosk&theme=${theme === "light" ? "light" : "dark"}&refresh=5s${range}`;
    return grafana.toString();
  } finally {
    clearTimeout(timer);
  }
}
