#!/usr/bin/env python3
"""KLTN: local, reversible frontend patch and expanded Phase 8 dashboard.

Source contract checked against KLTN_App commit 0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6.
Does not write SQLite, credentials, firmware, or GitHub. Import the new JSON
manually into Grafana using the correct read-only workspace datasource.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import shutil
import sys
import time
import uuid


HELPER = '''import { store } from "@/lib/storage";
import { DEFAULT_SERVER } from "@/utils/serverHistory";

// Resolve the dashboard of the SAVED API server, never a hard-coded device UID.
// Only the public /health identity is used. Never put an API token in Grafana URLs.
export async function getPhase8GrafanaUrl(theme: string): Promise<string> {
  const raw = await store.get("server");
  const server = (raw || DEFAULT_SERVER).trim().replace(/\\/+$/, "");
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
'''

OLD_EFFECT = '''  useEffect(() => {
    store.get("server").then((s) => {
      const clean = (s || DEFAULT_SERVER).trim().replace(/\\/+$/, "");
      const base3000 = clean.replace(/:\\d+$/, ":3000");
      const finalBase = base3000.includes(":3000") ? base3000 : `${base3000}:3000`;
      const themeParam = resolvedTheme === "light" ? "light" : "dark";
      setGrafanaUrl(`${finalBase}/d/kltn-smart-energy-v1?kiosk&theme=${themeParam}`);
    });
  }, [resolvedTheme]);'''

NEW_EFFECT = '''  const [grafanaError, setGrafanaError] = useState<string | null>(null);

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
  }, [resolvedTheme, reloadKey]));'''

OLD_LOADING = '''        {!grafanaUrl ? (
          <View style={styles.center}>
            <ActivityIndicator size="small" color={colors.accent} />
          </View>
        ) : Platform.OS === "web" ? ('''
NEW_LOADING = '''        {grafanaError ? (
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
        ) : Platform.OS === "web" ? ('''

OLD_OPEN = '''  const openGrafana = async () => {
    const clean = (server || DEFAULT_SERVER).trim().replace(/\\/+$/, "");
    const base3000 = clean.replace(/:\\d+$/, ":3000");
    const finalBase = base3000.includes(":3000") ? base3000 : `${base3000}:3000`;
    const url = `${finalBase}/d/kltn-smart-energy-v1?kiosk`;

    try {
      if (Platform.OS === "web" && typeof window !== "undefined") {
        window.open(url, "_blank", "noopener,noreferrer");
      } else {
        const supported = await Linking.canOpenURL(url);
        if (supported) {
          await Linking.openURL(url);
        } else {
          Alert.alert("Lỗi", `Không thể mở đường dẫn Grafana: ${url}`);
        }
      }
    } catch {
      Alert.alert("Lỗi", `Không thể mở Grafana tại ${url}`);
    }
  };'''

NEW_OPEN = '''  const openGrafana = async () => {
    // Reserve a tab in the original click event, before awaiting /health.
    // Otherwise some browsers block the new tab as an unsolicited popup.
    let popup: Window | null = null;
    try {
      if (Platform.OS === "web" && typeof window !== "undefined") {
        popup = window.open("about:blank", "_blank");
        if (!popup) throw new Error("Trình duyệt chặn cửa sổ mới. Hãy cho phép pop-up của App.");
        popup.opener = null;
      }
      const url = await getPhase8GrafanaUrl(resolvedTheme);
      if (popup) {
        popup.location.replace(url);
      } else {
        await Linking.openURL(url);
      }
    } catch (error: unknown) {
      if (popup && !popup.closed) popup.close();
      const message = error instanceof Error ? error.message : String(error);
      if (Platform.OS === "web" && typeof window !== "undefined") {
        window.alert(message);
      } else {
        Alert.alert("Không thể mở Grafana", message);
      }
    }
  };'''


def replace_once(text: str, old: str, new: str, label: str) -> str:
    if old == new:
        return text
    if old not in text and new in text:
        return text
    if text.count(old) != 1:
        raise ValueError(f"Unexpected source in {label}. No patch applied. Check local changes.")
    return text.replace(old, new, 1)


def patch_tab(text: str) -> str:
    text = replace_once(text,
        'import React, { useEffect, useState } from "react";',
        'import React, { useState } from "react";\nimport { useFocusEffect } from "expo-router";',
        'grafana.tsx React import')
    # Remove the obsolete direct storage import without requiring the user to change other files.
    old = 'import { store } from "@/lib/storage";\n'
    if old in text:
        if text.count(old) != 1:
            raise ValueError('Unexpected storage import in grafana.tsx')
        text = text.replace(old, '', 1)
    text = replace_once(text,
        'import { DEFAULT_SERVER } from "@/utils/serverHistory";',
        'import { getPhase8GrafanaUrl } from "@/utils/grafanaPhase8";',
        'grafana.tsx helper import')
    text = replace_once(text, OLD_EFFECT, NEW_EFFECT, 'grafana.tsx URL effect')
    text = replace_once(text, OLD_LOADING, NEW_LOADING, 'grafana.tsx loading block')
    if 'kltn-smart-energy-v1' in text:
        raise ValueError('Unexpected old dashboard reference in grafana.tsx')
    return text


def patch_settings(text: str) -> str:
    old = 'import { getServerHistory, saveServerToHistory, DEFAULT_SERVER } from "@/utils/serverHistory";'
    new = old + '\nimport { getPhase8GrafanaUrl } from "@/utils/grafanaPhase8";'
    if new not in text:
        text = replace_once(text, old, new, 'settings.tsx helper import')
    text = replace_once(text, OLD_OPEN, NEW_OPEN, 'settings.tsx openGrafana')
    if 'kltn-smart-energy-v1' in text:
        raise ValueError('Unexpected old dashboard reference in settings.tsx')
    return text


def prepare_app(project: Path) -> dict[Path, str]:
    root = project / 'app' / 'src'
    tab = root / 'app' / '(tabs)' / 'grafana.tsx'
    settings = root / 'app' / '(tabs)' / 'settings.tsx'
    helper = root / 'utils' / 'grafanaPhase8.ts'
    if not helper.parent.is_dir():
        raise ValueError('App utils directory not found')
    if helper.exists() and helper.read_text(encoding='utf-8-sig') != HELPER:
        raise ValueError(f'Refusing to overwrite existing custom helper: {helper}')
    return {tab: patch_tab(tab.read_text(encoding='utf-8-sig')),
            settings: patch_settings(settings.read_text(encoding='utf-8-sig')),
            helper: HELPER}


def expanded_dashboard(cfg, build, panel):
    data = build(cfg)
    old = {p['id']: p for p in data['panels']}
    if set(old) != set(range(1, 16)):
        raise ValueError('Unexpected Phase 8 dashboard layout; check grafana_v8.py revision')
    if data.get('uid') != 'p8-' + cfg.run_id[:20]:
        raise ValueError('Dashboard/workspace identity mismatch')
    dev, source = cfg.device_id, cfg.source
    latest = (f"device_id='{dev}' AND source='{source}' AND flag=0")
    raw = latest + ' AND ts >= $__from/1000.0 AND ts < $__to/1000.0'
    width = 'MAX(1,CAST(($__to-$__from)/1000.0/1800 AS INTEGER)+1)'
    fields = [('p', 'Công suất', 'watt', 1), ('v', 'Điện áp RMS', 'volt', 1),
              ('i', 'Dòng điện', 'amp', 3), ('e', 'Điện năng tích lũy', 'kwatth', 5),
              ('pf', 'Hệ số công suất PF', 'none', 3), ('f', 'Tần số', 'hertz', 2)]
    stats = []
    for n, (col, title, unit, decimals) in enumerate(fields, 16):
        sql = (f'SELECT {col} AS value FROM clean_samples WHERE {latest} '
               'ORDER BY ts DESC,recv_ts DESC,boot DESC,seq DESC LIMIT 1')
        p = panel(n, title + ' — mẫu cuối', sql, unit=unit,
                  description='Mẫu hợp lệ gần nhất của workspace; có thể cũ khi nguồn dừng. Xem tuổi mẫu và nguồn ở bảng bên dưới. Điện năng e là bộ đếm theo phiên, có thể reset.')
        p['type'] = 'stat'
        p['fieldConfig']['defaults']['decimals'] = decimals
        p['options'] = {'reduceOptions': {'values': False, 'calcs': ['lastNotNull'], 'fields': ''},
                        'orientation': 'auto', 'textMode': 'value', 'colorMode': 'none',
                        'graphMode': 'none', 'justifyMode': 'auto'}
        p['gridPos'] = {'x': (n-16)*4, 'y': 0, 'w': 4, 'h': 4}
        stats.append(p)
    extras = {}
    # e is a cumulative counter, not energy consumed in each bucket. Show the last
    # sample in each display bucket rather than averaging the counter or summing it.
    energy_sql = f'''WITH binned AS (
 SELECT ts,e,ROW_NUMBER() OVER (
  PARTITION BY CAST((ts-$__from/1000.0)/({width}) AS INTEGER)
  ORDER BY ts DESC,recv_ts DESC,boot DESC,seq DESC) AS rn
 FROM clean_samples WHERE {raw}
) SELECT ts AS time,e AS energy_kwh FROM binned WHERE rn=1 ORDER BY time LIMIT 1800'''
    extras[22] = panel(22, 'Điện năng tích lũy — kWh', energy_sql, kind='timeseries', unit='kwatth',
        description='Giá trị cuối trong nhóm thời gian hiển thị. Bộ đếm e có thể reset giữa các boot; không cộng các giá trị này để tính tổng tiêu thụ.')
    for n,col,title,unit in [(23,'pf','Hệ số công suất PF','none'),(24,'f','Tần số — Hz','hertz')]:
        sql = (f'SELECT MIN(ts) AS time,AVG({col}) AS {col} FROM clean_samples WHERE {raw} '
               f'GROUP BY CAST((ts-$__from/1000.0)/({width}) AS INTEGER) ORDER BY time LIMIT 1800')
        extras[n] = panel(n,title,sql,kind='timeseries',unit=unit,
                          description='Giá trị trung bình theo nhóm thời gian hiển thị, tối đa 1800 điểm.')
    extras[25] = panel(25, 'Cảnh báo và sự kiện gần nhất',
        f"SELECT datetime(detected_at,'unixepoch') AS event_utc,kind,value,threshold,note FROM events WHERE device_id='{dev}' ORDER BY detected_at DESC,id DESC LIMIT 200",
        description='Tối đa 200 sự kiện của thiết bị trong workspace. Nguồn simulation là thử nghiệm; không chứng minh thiết bị thật vi phạm ngưỡng.')
    extras[26] = panel(26, 'Trạng thái thiết bị / kết nối',
        f"SELECT device_id,presence,datetime(last_presence_at,'unixepoch') AS presence_utc,datetime(last_valid_at,'unixepoch') AS last_valid_utc,ROUND(unixepoch()-last_valid_at,1) AS last_valid_age_s,last_boot,last_seq FROM phase8_device_state WHERE device_id='{dev}'",
        description='Trạng thái được ghi lần cuối, không tự chứng minh kết nối đang hoạt động. Đọc thêm tuổi mẫu mới nhất.')
    extras[27] = panel(27, 'Chẩn đoán đường truyền MQTT',
        f"SELECT kind,COUNT(*) AS total,AVG(value) AS avg_value FROM link_stats WHERE device_id='{dev}' GROUP BY kind ORDER BY kind",
        description='Thống kê toàn workspace của thiết bị. Khoảng cách seq quan sát không tương đương tỷ lệ mất gói mạng toàn bộ.')
    all_panels = {**old, **extras}
    order = [1,2,3,4,5,22,23,24,6,7,8,25,9,26,10,27,11,12,13,14,15]
    panels = list(stats)
    y = 4
    for i in range(0,len(order),2):
        pair = order[i:i+2]
        h = 6 if i == 0 else 8
        for j,n in enumerate(pair):
            p = all_panels[n]
            p['gridPos'] = {'x':j*12,'y':y,'w':12 if len(pair)==2 else 24,'h':h}
            panels.append(p)
        y += h
    data['panels'] = panels
    data['title'] += ' — Full'
    data['description'] = ('Đủ 6 thông số mẫu cuối, lịch sử, MQTT, cảnh báo và dự báo theo đúng workspace. '
                           'Review giữ thời điểm dự báo lịch sử; simulation/hardware chưa có ML thì No data là đúng.')
    if cfg.mode != 'review':
        data['time'] = {'from':'now-24h','to':'now+24h'}
    return data


def check_dashboard(cfg, data, connection) -> int:
    ids = [p['id'] for p in data['panels']]
    if len(ids) != len(set(ids)) or len(ids) != 27:
        raise ValueError('Invalid expanded dashboard panel IDs/count')
    count = 0
    with connection(cfg, readonly=True) as conn:
        # Broad, bounded test range checks schema and SQL macros, not UI rendering.
        end = str((int(time.time()) + 172800) * 1000)
        for p in data['panels']:
            for target in p.get('targets', []):
                sql = target['rawQueryText'].replace('$__from','0').replace('$__to',end)
                cur = conn.execute(sql)
                cur.fetchmany(1)
                if target.get('queryType') == 'time series' and 'time' not in [d[0] for d in cur.description]:
                    raise ValueError('Missing time column: ' + p['title'])
                cur.close()
                count += 1
    return count


def atomic_write(path: Path, data: bytes):
    temp = path.with_name(path.name + '.patch-' + uuid.uuid4().hex + '.tmp')
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        if temp.exists():
            temp.unlink()


def apply_files(changes: dict[Path, str], backup_parent: Path, project: Path):
    pending = {}
    for path, text in changes.items():
        old = path.read_bytes() if path.exists() else None
        if old is not None and old.decode('utf-8-sig').replace('\r\n','\n') == text:
            continue
        new = text.encode('utf-8')
        if old and b'\r\n' in old:
            new = text.replace('\n','\r\n').encode('utf-8')
        if old and old.startswith(b'\xef\xbb\xbf'):
            new = b'\xef\xbb\xbf'+new
        pending[path] = (old,new)
    if not pending:
        print('All requested files already match; no writes needed.')
        return
    backup = backup_parent / ('grafana_patch_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    backup.mkdir(parents=True,exist_ok=False)
    manifest = []
    for i,(path,(old,new)) in enumerate(pending.items()):
        copy = backup / f'{i:02d}_{path.name}'
        if old is not None:
            shutil.copy2(path,copy)
        manifest.append({'target':str(path),'backup':str(copy) if old is not None else None})
    (backup/'restore_manifest.json').write_text(json.dumps(manifest,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    written = []
    try:
        for path,(old,new) in pending.items():
            if (path.read_bytes() if path.exists() else None) != old:
                raise ValueError(f'File changed during patch preparation: {path}')
            atomic_write(path,new)
            written.append(path)
            print('UPDATED:',path)
    except BaseException:
        for path in reversed(written):
            old = pending[path][0]
            if old is None:
                path.unlink()
            else:
                atomic_write(path,old)
        raise
    print('BACKUP:',backup)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project',required=True,help='Existing KLTN_App checkout root (contains app and energy-system)')
    parser.add_argument('--workspace',required=True,help='Existing Phase 8 workspace directory')
    parser.add_argument('--dashboard-only',action='store_true',help='Only generate expanded JSON for another workspace; do not edit App')
    args = parser.parse_args()
    project = Path(args.project).expanduser().resolve(strict=True)
    backend = project/'energy-system'/'backend'
    sys.path.insert(0,str(backend))
    from phase8_common import load, connection
    from grafana_v8 import build, _panel
    cfg = load(args.workspace)
    changes = {} if args.dashboard_only else prepare_app(project)
    data = expanded_dashboard(cfg,build,_panel)
    count = check_dashboard(cfg,data,connection)
    print('WORKSPACE:',cfg.workspace)
    print('MODE:',cfg.mode,'SOURCE:',cfg.source,'DEVICE:',cfg.device_id)
    print('DATABASE (READ-ONLY):',cfg.db_path)
    print('DASHBOARD UID:',data['uid'])
    print('SQL QUERIES:',count,'OK (schema/SQL, not browser validation)')
    output = cfg.workspace/'phase8_dashboard_full.json'
    changes[output] = json.dumps(data,ensure_ascii=False,indent=2)+'\n'
    apply_files(changes,cfg.workspace.parent,project)
    print('IMPORT JSON:',output)
    print('Keep existing datasource; import with matching workspace UID. Export old Grafana dashboard first.')
    print('RESULT: LOCAL GRAFANA PATCH READY (restart Expo and verify browser UI)')


if __name__ == '__main__':
    try:
        main()
    except (ValueError,OSError,ImportError) as exc:
        print('PATCH FAILED:',exc,file=sys.stderr)
        sys.exit(1)
