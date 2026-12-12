"""Generate device-scoped Grafana queries for the exact Phase 8 workspace."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from phase8_common import connection

DS = {"type": "frser-sqlite-datasource", "uid": "${DS_PHASE8_SQLITE}"}


def _target(sql, ref="A", time_series=False):
    return {"refId": ref, "datasource": DS, "queryType": "time series" if time_series else "table",
            "rawQueryText": sql, "timeColumns": ["time"] if time_series else []}


def _panel(number, title, sql, *, kind="table", unit=None, description=""):
    defaults = {"noValue": "No data"}
    if unit:
        defaults["unit"] = unit
    if kind == "timeseries":
        defaults["custom"] = {"drawStyle": "points", "showPoints": "always", "pointSize": 3,
                              "spanNulls": False, "lineWidth": 0}
    return {"id": number, "title": title, "type": kind, "datasource": DS,
            "description": description, "gridPos": {"x": ((number-1)%2)*12, "y": ((number-1)//2)*8, "w": 12, "h": 8},
            "targets": [_target(sql, time_series=kind == "timeseries")],
            "fieldConfig": {"defaults": defaults, "overrides": []},
            "options": {"showHeader": True} if kind == "table" else {"legend": {"displayMode": "list", "placement": "bottom"}}}


def build(cfg):
    # device_id has already passed the strict identifier allowlist.
    dev = cfg.device_id
    source = cfg.source
    raw_filter = f"device_id='{dev}' AND source='{source}' AND flag=0 AND ts >= $__from / 1000.0 AND ts < $__to / 1000.0"
    quality_filter = f"device_id='{dev}' AND source='{source}' AND slot >= $__from / 1000.0 AND slot < $__to / 1000.0"
    width = "MAX(1,CAST(($__to-$__from)/1000.0/1800 AS INTEGER)+1)"
    def display_series(column, alias):
        return (f"SELECT MIN(ts) AS time,AVG({column}) AS {alias} FROM clean_samples WHERE {raw_filter} "
                f"GROUP BY CAST((ts-$__from/1000.0)/({width}) AS INTEGER) ORDER BY time LIMIT 1800")
    display_note = "Trung bình theo nhóm thời gian để hiển thị tối đa 1800 điểm; không phải phép tổng hợp V5 dùng cho ML. Xem bảng mẫu mới nhất để đọc giá trị từng mẫu."
    panels = [
        _panel(1, "Workspace / nguồn dữ liệu", "SELECT key,value FROM phase8_meta WHERE key IN ('run_id','device_id','mode','source') ORDER BY key", description="Đối chiếu run_id với /health và phase8.py report."),
        _panel(2, "Mẫu hợp lệ mới nhất / độ tuổi", f"SELECT device_id,source,datetime(ts,'unixepoch') AS sample_utc,round(unixepoch()-ts,1) AS age_seconds,v,i,p,e,f,pf,relay_state FROM clean_samples WHERE device_id='{dev}' AND source='{source}' AND flag=0 ORDER BY ts DESC LIMIT 1", description="Không lọc thời gian ở bảng này. Giá trị có thể cũ; phải xem age_seconds."),
        _panel(3, "Công suất tác dụng — W", display_series("p","power_w"), kind="timeseries", unit="watt", description=display_note),
        _panel(4, "Điện áp — V", display_series("v","voltage_v"), kind="timeseries", unit="volt", description=display_note),
        _panel(5, "Dòng điện — A", display_series("i","current_a"), kind="timeseries", unit="amp", description=display_note),
        _panel(6, "Chất lượng khoảng 15 phút", f"SELECT datetime(slot,'unixepoch') AS slot_utc,source,status,covered_seconds,coverage,conflicting_seconds,rejected_rows FROM phase5_slot_quality WHERE {quality_filter} ORDER BY slot", description="accepted yêu cầu >=720 giây hợp lệ, đã đóng thêm 30s."),
        _panel(7, "Công suất trung bình 15 phút — W", f"SELECT slot AS time,p_avg_observed_w AS power_w FROM phase5_slot_quality WHERE {quality_filter} AND status='accepted' ORDER BY slot", kind="timeseries", unit="watt"),
        _panel(8, "Điện năng danh định và ước tính — kWh", f"SELECT datetime(slot,'unixepoch') AS slot_utc,status,coverage,energy_observed_nominal_kwh,energy_estimated_kwh,energy_full_nominal_kwh FROM phase5_slot_quality WHERE {quality_filter} ORDER BY slot", description="Tổng danh định 1 giây và ước tính cả khoảng được tách riêng. Khoảng thiếu không được diễn giải thành điện năng đo đầy đủ."),
        _panel(9, "Kết quả nhận MQTT", f"SELECT outcome,detail,COUNT(*) AS n FROM rx_log WHERE device_id='{dev}' AND recv_ts >= $__from/1000.0 AND recv_ts < $__to/1000.0 GROUP BY outcome,detail ORDER BY outcome,detail"),
        _panel(10, "Tiến trình tích hợp", "SELECT component,datetime(updated_at,'unixepoch') AS updated_utc,state,detail FROM phase8_runtime ORDER BY component", description="Đối chiếu thời gian cập nhật; một trạng thái lưu trước đó không chứng minh tiến trình vẫn còn chạy.")
    ]
    kind = "review" if cfg.mode == "review" else "live"
    for n, model in enumerate(("naive", "arima", "xgboost"), 11):
        # Sidecar schema/provenance is validated by forecast_v8; only a run of
        # this profile is eligible, even if a copied DB contains legacy outputs.
        sql = f"""SELECT f.slot AS time,f.p_hat AS {model}_power_w FROM forecasts f
WHERE f.device_id='{dev}' AND f.model='{model}' AND f.made_at=(
SELECT MAX(r.made_at) FROM phase8_forecast_runs r WHERE r.device_id='{dev}' AND r.source='{source}' AND r.kind='{kind}')
AND f.slot >= $__from/1000.0 AND f.slot < $__to/1000.0 ORDER BY f.slot"""
        panels.append(_panel(n, f"Dự báo 24 giờ — {model}", sql, kind="timeseries", unit="watt",
            description="Review: dự báo lịch sử từ fixture. Live: chỉ có kết quả sau khi dữ liệu V5 đủ điều kiện."))
    panels.append(_panel(14,"Nguồn và thời gian dự báo",
        f"SELECT source,kind,datetime(origin_utc,'unixepoch') AS forecast_start_utc,datetime(origin_utc+86400,'unixepoch') AS forecast_end_utc,datetime(made_at,'unixepoch') AS made_at_utc FROM phase8_forecast_runs WHERE device_id='{dev}' AND source='{source}' AND kind='{kind}' ORDER BY made_at DESC LIMIT 1",
        description="review giữ ngày lịch sử của demo. live chỉ xuất hiện sau khi đủ dữ liệu V5."))
    panels.append(_panel(15,"Đánh giá trên các cửa sổ test lịch sử",
        f"SELECT model,mae,rmse,wape,smape,n FROM forecast_metrics WHERE made_at=(SELECT MAX(made_at) FROM phase8_forecast_runs WHERE device_id='{dev}' AND source='{source}' AND kind='{kind}') ORDER BY model",
        description="MAE/RMSE: W. WAPE/sMAPE: %. Đây là metric backtest, chưa phải sai số của 96 bước dự báo cuối."))
    if cfg.mode == "review":
        with connection(cfg, readonly=True) as c:
            bounds = c.execute("""SELECT MIN(slot),MAX(slot) FROM forecasts WHERE device_id=? AND made_at=(
                SELECT MAX(made_at) FROM phase8_forecast_runs WHERE device_id=? AND source=? AND kind='review')""", (dev,dev,source)).fetchone()
        if bounds[0] is not None:
            time_range = {"from": datetime.fromtimestamp(bounds[0], timezone.utc).isoformat(),
                          "to": datetime.fromtimestamp(bounds[1]+900, timezone.utc).isoformat()}
        else:
            time_range = {"from": "2026-10-12T17:00:00Z", "to": "2026-10-13T17:00:00Z"}
    else:
        time_range = {"from": "now-30m", "to": "now+24h"}
    return {"id": None, "uid": "p8-" + cfg.run_id[:20],
            "title": f"KLTN Phase 8 — {cfg.mode} — {dev}", "schemaVersion": 39,
            "version": 1, "editable": True, "timezone": "Asia/Ho_Chi_Minh", "refresh": "5s",
            "tags": ["KLTN", "Phase8", cfg.mode, cfg.source], "time": time_range,
            "__inputs": [{"name": "DS_PHASE8_SQLITE", "label": "Phase 8 SQLite", "description": str(cfg.db_path),
                "type": "datasource", "pluginId": "frser-sqlite-datasource", "pluginName": "SQLite"}],
            "templating": {"list": []}, "annotations": {"list": []}, "panels": panels}


def generate(cfg):
    data = build(cfg)
    path = cfg.workspace / "phase8_dashboard.json"
    temp = cfg.workspace / "phase8_dashboard.json.tmp"
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    temp.replace(path)
    return path


def check_queries(cfg):
    dashboard = json.loads((cfg.workspace / "phase8_dashboard.json").read_text(encoding="utf-8"))
    if dashboard["uid"] != "p8-" + cfg.run_id[:20]:
        raise ValueError("Grafana dashboard workspace identity mismatch")
    count = 0
    with connection(cfg, readonly=True) as c:
        for panel in dashboard["panels"]:
            for target in panel.get("targets", []):
                sql = target["rawQueryText"].replace("$__from", "0").replace("$__to", str((int(time.time())+172800)*1000))
                cursor = c.execute(sql)
                cursor.fetchmany(1)
                if target.get("queryType") == "time series" and "time" not in [d[0] for d in cursor.description]:
                    raise ValueError("Time series query lacks time column")
                cursor.close()
                count += 1
    print("GRAFANA SQL QUERIES:", count, "OK (SQL/JSON check; not Grafana UI acceptance)")
    return count
