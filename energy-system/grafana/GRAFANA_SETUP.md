# HƯỚNG DẪN CÀI ĐẶT & TÍCH HỢP GRAFANA OSS (KLTN SMART ENERGY)

Tài liệu này hướng dẫn cài đặt **Grafana OSS** trên Windows và kết nối tự động tới cơ sở dữ liệu `energy.db` (SQLite WAL mode) thông qua thư mục Provisioning có sẵn tại `energy-system/grafana/`.

---

## 1. Cài đặt Grafana OSS trên Windows
1. Tải bản cài đặt **Grafana OSS (Windows `.msi` hoặc `.zip`)** tại trang chủ chính thức:  
   `https://grafana.com/grafana/download?platform=windows`
2. Tiến hành cài đặt vào đường dẫn mặc định:  
   `C:\Program Files\GrafanaLabs\grafana\`

---

## 2. Cài đặt Plugin SQLite Datasource (`frser-sqlite-datasource` v4.0.6)
Mở PowerShell với quyền **Administrator** và chạy lệnh sau:

```powershell
cd "C:\Program Files\GrafanaLabs\grafana\bin"
.\grafana.exe cli plugins install frser-sqlite-datasource 4.0.6
```
*(Nếu muốn cài bản mới nhất tương thích, có thể bỏ `4.0.6`: `.\grafana.exe cli plugins install frser-sqlite-datasource`)*

---

## 3. Khởi chạy hệ thống & Tự động nạp Dashboard
1. Mở PowerShell tại `D:\Study\KLTN\App\energy-system\backend` và chạy:
   ```powershell
   .\start_all.ps1
   ```
   Script sẽ tự động:
   - Chạy `migrate_grafana_views.py` để đảm bảo `energy.db` bật `WAL mode` và có đủ 4 SQL VIEW (`telemetry_raw`, `telemetry_15min`, `forecast_results`, `ingest_stats`).
   - Khởi động Mosquitto, `ingest.py`, `scheduler.py`, `api.py` và `grafana-server.exe` (với tham số trỏ thẳng tới `energy-system/grafana/provisioning`).
2. Truy cập trình duyệt: `http://localhost:3000` (Tài khoản mặc định: `admin` / `admin`).
3. Vào mục **Dashboards $\rightarrow$ KLTN Smart Energy $\rightarrow$ KLTN Smart Energy Monitoring Dashboard** (chu kỳ làm mới tự động `5s`).

---

## 4. Xuất báo cáo đo độ trễ nghiệm thu EXP-05 (MT6)
Để thu thập số liệu độ trễ hiển thị và tỷ lệ khớp tiếp điểm rơ-le:
1. Bật biến môi trường `ENABLE_EXP05_LOG=true` trước khi chạy `api.py` (trong `set_env.ps1` hoặc PowerShell: `$env:ENABLE_EXP05_LOG="true"`).
2. Thực hiện các kịch bản thử nghiệm trên Dashboard / App.
3. Chạy script xuất file CSV tổng hợp `median`, `P95` và tỷ lệ khớp tiếp điểm:
   ```powershell
   cd "D:\Study\KLTN\App\energy-system\backend"
   .\.venv\Scripts\python export_exp05_report.py
   ```
   Kết quả sẽ được lưu tại `energy-system/backend/exp05_results.csv`.
