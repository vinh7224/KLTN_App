PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

-- Bảng mẫu dữ liệu thô nhận từ MQTT Broker (giữ tối đa 30 ngày)
CREATE TABLE IF NOT EXISTS raw_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT,
    recv_ts REAL,
    topic TEXT,
    payload TEXT
);
CREATE INDEX IF NOT EXISTS ix_raw_recv_ts ON raw_samples(recv_ts);

-- Bảng dữ liệu sạch từ PZEM-004T (flag: 0=tốt, 1=ngoài khoảng hợp lệ, 2=lỗi đọc)
CREATE TABLE IF NOT EXISTS clean_samples (
    device_id TEXT,
    boot INTEGER,
    seq INTEGER,
    ts INTEGER,
    v REAL,
    i REAL,
    p REAL,
    e REAL,
    f REAL,
    pf REAL,
    flag INTEGER DEFAULT 0,
    recv_ts REAL,
    PRIMARY KEY (device_id, boot, seq)
);
CREATE INDEX IF NOT EXISTS ix_clean_ts ON clean_samples(device_id, ts);

-- Bảng dữ liệu tổng hợp theo khung 15 phút (slot là epoch UTC đầu khung, completeness = n/900)
CREATE TABLE IF NOT EXISTS agg_15min (
    device_id TEXT,
    slot INTEGER,
    p_avg REAL,
    n_samples INTEGER,
    completeness REAL,
    PRIMARY KEY (device_id, slot)
);
CREATE INDEX IF NOT EXISTS ix_agg_slot ON agg_15min(device_id, slot);

-- Bảng dự báo công suất 96 bước (24h)
CREATE TABLE IF NOT EXISTS forecasts (
    device_id TEXT,
    made_at INTEGER,
    slot INTEGER,
    step INTEGER,
    p_hat REAL,
    model TEXT,
    PRIMARY KEY (device_id, made_at, slot, model)
);
CREATE INDEX IF NOT EXISTS ix_forecasts_made_at ON forecasts(made_at, model);

-- Bảng đánh giá chất lượng mô hình dự báo
CREATE TABLE IF NOT EXISTS forecast_metrics (
    made_at INTEGER,
    model TEXT,
    mae REAL,
    rmse REAL,
    wape REAL,
    smape REAL,
    n INTEGER,
    PRIMARY KEY (made_at, model)
);

-- Bảng cấu hình ngưỡng bảo vệ tại biên cho từng thiết bị
CREATE TABLE IF NOT EXISTS device_config (
    device_id TEXT PRIMARY KEY,
    v_min REAL DEFAULT 200.0,
    v_max REAL DEFAULT 245.0,
    i_max REAL DEFAULT 10.0,
    p_max REAL DEFAULT 2000.0,
    updated_at INTEGER
);

-- Bảng ghi nhận log đo độ trễ nghiệm thu EXP-05 (MT6)
CREATE TABLE IF NOT EXISTS exp05_metrics_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id TEXT UNIQUE,
    kind TEXT, -- 'telemetry' | 'alert'
    t_database_commit_utc INTEGER,
    t_dashboard_first_visible_utc INTEGER,
    latency_ms INTEGER,
    created_at INTEGER
);
CREATE INDEX IF NOT EXISTS ix_exp05_record_id ON exp05_metrics_log(record_id);

-- Bảng audit log nghiệm thu MT6 / EXP-05
CREATE TABLE IF NOT EXISTS exp05_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT,
    event_type TEXT,
    t_condition_detected_utc INTEGER,
    t_database_commit_utc INTEGER,
    target_relay_state TEXT,
    independent_contact_state TEXT,
    is_matched INTEGER,
    refresh_interval_ms INTEGER
);
CREATE INDEX IF NOT EXISTS ix_exp05_audit_event_id ON exp05_audit_log(event_id);

-- ==============================================================================
-- GRAFANA COMPATIBILITY VIEWS (TƯƠNG THÍCH ĐỀ CƯƠNG KLTN)
-- ==============================================================================

CREATE VIEW IF NOT EXISTS telemetry_raw AS
SELECT
    rowid AS id,
    device_id,
    ts AS ts_utc,
    v AS voltage,
    i AS current,
    p AS power,
    e AS energy,
    f AS frequency,
    pf,
    relay_state,
    CASE WHEN flag = 0 THEN 1 ELSE 0 END AS is_valid
FROM clean_samples;

CREATE VIEW IF NOT EXISTS telemetry_15min AS
SELECT
    slot AS window_start_utc,
    device_id,
    p_avg AS avg_power_w,
    ROUND((p_avg * 0.25) / 1000.0, 4) AS energy_kwh,
    n_samples AS sample_count,
    completeness AS coverage_ratio
FROM agg_15min;

CREATE VIEW IF NOT EXISTS forecast_results AS
SELECT
    made_at AS run_id,
    slot AS target_ts_utc,
    p_hat AS predicted_power_w,
    model AS model_name
FROM forecasts;

CREATE VIEW IF NOT EXISTS ingest_stats AS
SELECT
    rowid AS id,
    device_id,
    ts AS ts_utc,
    kind,
    value
FROM link_stats;

-- Bảng ghi nhận sự kiện cảnh báo và lệnh điều khiển rơ-le
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT,
    kind TEXT,
    value REAL,
    threshold REAL,
    detected_at INTEGER,
    cmd_id TEXT,
    cmd_sent_at INTEGER,
    cmd_acked_at INTEGER,
    verified INTEGER,
    note TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_detected_at ON events(detected_at);
CREATE INDEX IF NOT EXISTS ix_events_cmd_id ON events(cmd_id);

-- Bảng thống kê đường truyền mạng (recv, dup, disconnect, reconnect_s)
CREATE TABLE IF NOT EXISTS link_stats (
    device_id TEXT,
    ts INTEGER,
    kind TEXT,
    value REAL
);
CREATE INDEX IF NOT EXISTS ix_link_stats_ts ON link_stats(device_id, ts);

-- Bảng người dùng hệ thống (quản lý phân quyền JWT: role admin/viewer)
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    pw_hash TEXT NOT NULL,
    role TEXT NOT NULL
);
