import csv
import math
from pathlib import Path
from common import BASE_DIR, get_db, init_db


def percentile(sorted_vals, p):
    """Tính phân vị thứ p (0..100) theo phương pháp nội suy tuyến tính"""
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(sorted_vals[int(k)])
    d0 = sorted_vals[f] * (c - k)
    d1 = sorted_vals[c] * (k - f)
    return float(d0 + d1)


def export_report(output_path: Path = None):
    init_db()
    conn = get_db()

    # 1. Độ trễ hiển thị telemetry (ms)
    tele_rows = conn.execute(
        "SELECT latency_ms FROM exp05_metrics_log WHERE kind = 'telemetry' ORDER BY latency_ms ASC"
    ).fetchall()
    tele_latencies = [int(r["latency_ms"]) for r in tele_rows if r["latency_ms"] is not None]

    # 2. Độ trễ hiển thị cảnh báo (ms)
    alert_rows = conn.execute(
        "SELECT latency_ms FROM exp05_metrics_log WHERE kind = 'alert' ORDER BY latency_ms ASC"
    ).fetchall()
    alert_latencies = [int(r["latency_ms"]) for r in alert_rows if r["latency_ms"] is not None]

    # 3. Tỷ lệ khớp tiếp điểm (%)
    relay_rows = conn.execute(
        "SELECT verified FROM events WHERE kind = 'relay_cmd' AND verified IS NOT NULL"
    ).fetchall()
    n_cmd = len(relay_rows)
    n_match = sum(1 for r in relay_rows if r["verified"] == 1)
    contact_match_pct = round((100.0 * n_match / n_cmd), 2) if n_cmd > 0 else None

    # 4. Toàn bộ chi tiết log EXP-05
    all_logs = conn.execute(
        """
        SELECT id, record_id, kind, t_database_commit_utc, t_dashboard_first_visible_utc, latency_ms, created_at
        FROM exp05_metrics_log
        ORDER BY id ASC
        """
    ).fetchall()
    conn.close()

    tele_med = percentile(tele_latencies, 50)
    tele_p95 = percentile(tele_latencies, 95)
    alert_med = percentile(alert_latencies, 50)
    alert_p95 = percentile(alert_latencies, 95)

    out_file = output_path or (BASE_DIR / "exp05_results.csv")
    with open(out_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["=== SUMMARY METRICS (EXP-05 / MT6) ==="])
        writer.writerow(["Metric", "N", "Median (ms)", "P95 (ms)", "Rate (%)"])
        writer.writerow([
            "Telemetry Display Latency",
            len(tele_latencies),
            f"{tele_med:.2f}" if tele_med is not None else "N/A",
            f"{tele_p95:.2f}" if tele_p95 is not None else "N/A",
            "",
        ])
        writer.writerow([
            "Alert Display Latency",
            len(alert_latencies),
            f"{alert_med:.2f}" if alert_med is not None else "N/A",
            f"{alert_p95:.2f}" if alert_p95 is not None else "N/A",
            "",
        ])
        writer.writerow([
            "Contact Verification Match Rate",
            n_cmd,
            "",
            "",
            f"{contact_match_pct:.2f}" if contact_match_pct is not None else "N/A",
        ])
        writer.writerow([])
        writer.writerow(["=== RAW CLIENT ACK LOGS ==="])
        writer.writerow([
            "id",
            "record_id",
            "kind",
            "t_database_commit_utc",
            "t_dashboard_first_visible_utc",
            "latency_ms",
            "created_at",
        ])
        for row in all_logs:
            writer.writerow([
                row["id"],
                row["record_id"],
                row["kind"],
                row["t_database_commit_utc"],
                row["t_dashboard_first_visible_utc"],
                row["latency_ms"],
                row["created_at"],
            ])

    print(f"✅ Đã xuất báo cáo EXP-05 ra file: {out_file}")
    print(f"   - Telemetry Latency (N={len(tele_latencies)}): Median={tele_med}ms, P95={tele_p95}ms")
    print(f"   - Alert Latency     (N={len(alert_latencies)}): Median={alert_med}ms, P95={alert_p95}ms")
    print(f"   - Contact Match     (N={n_cmd}): {contact_match_pct}%")


if __name__ == "__main__":
    export_report()
