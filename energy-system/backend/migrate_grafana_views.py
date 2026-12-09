from common import get_db, init_db


def migrate():
    """
    Khởi tạo/cập nhật các VIEW tương thích Grafana và bảng exp05_audit_log trên energy.db.
    An toàn để chạy nhiều lần (idempotent), không làm ảnh hưởng đến bảng/cột của api.py.
    """
    init_db()
    conn = get_db()

    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")

    # Làm mới các VIEW để đảm bảo luôn khớp schema mới nhất
    views = [
        ("telemetry_raw", """
            CREATE VIEW telemetry_raw AS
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
        """),
        ("telemetry_15min", """
            CREATE VIEW telemetry_15min AS
            SELECT
                slot AS window_start_utc,
                device_id,
                p_avg AS avg_power_w,
                ROUND((p_avg * 0.25) / 1000.0, 4) AS energy_kwh,
                n_samples AS sample_count,
                completeness AS coverage_ratio
            FROM agg_15min;
        """),
        ("forecast_results", """
            CREATE VIEW forecast_results AS
            SELECT
                made_at AS run_id,
                slot AS target_ts_utc,
                p_hat AS predicted_power_w,
                model AS model_name
            FROM forecasts;
        """),
        ("ingest_stats", """
            CREATE VIEW ingest_stats AS
            SELECT
                rowid AS id,
                device_id,
                ts AS ts_utc,
                kind,
                value
            FROM link_stats;
        """),
    ]

    for name, ddl in views:
        conn.execute(f"DROP VIEW IF EXISTS {name};")
        conn.execute(ddl)

    conn.commit()
    conn.close()
    print("✅ [Migrate] Đã tạo/cập nhật thành công 4 Grafana VIEWs và bảng exp05_audit_log (WAL mode).")


if __name__ == "__main__":
    migrate()
