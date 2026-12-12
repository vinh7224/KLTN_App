# Giai đoạn 6 — Kết nối SQLite với Grafana

Phạm vi: kiểm tra trực quan dữ liệu mô phỏng, không đổi `energy.db`, datasource mặc
định, dashboard cũ, firmware, API hoặc scheduler. Không tạo dự báo giả. Ba dashboard
có UID mới; import thủ công, không chép vào thư mục provisioning hiện có.

## 1. Đặt file vào backend

Giải nén các file vào `D:\Study\KLTN\App\energy-system\backend`.

- `phase6_grafana.py`: generator JSON và kiểm tra SQL chỉ đọc.
- `test_phase6_grafana.py`: 5 nhóm kiểm thử, dùng lại common.py, pipeline_v3.py,
  aggregate_v5.py, demo_phase5.py và các dependency của giai đoạn trước.
- `phase6_demo.json`: 8 khoảng fixture, 5 khoảng đủ dữ liệu.
- `phase6_normal900.json`: dữ liệu MQTT 900 mẫu, 2 khoảng đều thiếu.
- `phase6_live.json`: thử refresh từ SQLite do Ingest V3 đang ghi.
- `VALIDATION_PHASE6.txt`: kết quả kiểm thử cục bộ; chưa chạy Grafana Windows.

Không cài thêm pip. Các JSON đã được tạo; lệnh `generate --out <new-folder>` chỉ
cần dùng khi muốn tái tạo, từ chối ghi đè file có sẵn. Không sửa JSON trước khi
chạy check nếu muốn xác nhận đúng bản phát hành.

## 2. Kiểm thử dữ liệu đầu vào và SQL

```powershell
Set-Location "D:\Study\KLTN\App\energy-system\backend"
.\.venv\Scripts\Activate.ps1
python -m unittest -v test_phase6_grafana
if ($LASTEXITCODE -ne 0) { throw "Unit tests failed" }
$demo = "D:\Study\KLTN\backups\phase5\demo_20261212_020656\review\working.sqlite3"
$normal = "D:\Study\KLTN\backups\phase5\normal900_20261212_020730\working.sqlite3"
python phase6_grafana.py check --profile demo --db "$demo"
if ($LASTEXITCODE -ne 0) { throw "Demo SQL failed" }
python phase6_grafana.py check --profile normal900 --db "$normal"
if ($LASTEXITCODE -ne 0) { throw "Normal900 SQL failed" }
```

Mong đợi 5 tests OK; mỗi profile lịch sử có 18 câu SQL OK. Demo có (8,5,2,1),
normal900 (2,0,2,0), theo thứ tự tổng khoảng / đạt / thiếu / rỗng. Kiểm tra
integrity, nguồn, timestamp, coverage và nulls. File nguồn mở `mode=ro`, bật
`query_only`; không thực hiện migration hay thay đổi dữ liệu.

## 3. Kiểm tra Grafana đang có

Không chạy `start_all.ps1` chỉ để kiểm tra Grafana: script cũ chạy thêm Ingest,
Scheduler (có xóa raw cũ) và API. Kiểm tra trước:

```powershell
Get-Service -Name '*grafana*' -ErrorAction SilentlyContinue
Get-Process -Name grafana,grafana-server -ErrorAction SilentlyContinue
Test-NetConnection 127.0.0.1 -Port 3000
Invoke-RestMethod 'http://127.0.0.1:3000/api/health'
```

Nếu health trả `database: ok`, ghi lại `version` và mở http://127.0.0.1:3000.
Nếu cổng không mở, kiểm tra service và binary thực tế. Repo ghi đường dẫn mặc định:
`C:\Program Files\GrafanaLabs\grafana`. Nếu chưa chạy Grafana và đã cài bản có
`grafana.exe`, có thể chạy foreground riêng trên loopback (không chạy nếu instance
khác đang dùng cổng hoặc cùng Grafana data directory):

```powershell
$GrafanaHome = 'C:\Program Files\GrafanaLabs\grafana'
Test-Path "$GrafanaHome\bin\grafana.exe"
& "$GrafanaHome\bin\grafana.exe" --version
& "$GrafanaHome\bin\grafana.exe" cli --homepath "$GrafanaHome" plugins ls
$env:GF_SERVER_HTTP_ADDR = '127.0.0.1'
$env:GF_AUTH_ANONYMOUS_ENABLED = 'false'
$env:GF_SECURITY_ALLOW_EMBEDDING = 'false'
& "$GrafanaHome\bin\grafana.exe" server --homepath "$GrafanaHome"
```

Các biến trên chỉ áp dụng process được khởi chạy từ terminal này. Không sửa cấu
hình của instance đang hoạt động. Nếu dùng service đã cài đặt, có thể khởi động
service đó với quyền phù hợp sau khi xác nhận tên và cấu hình. Nếu đường dẫn hay
CLI khác, xem phiên bản/help và tài liệu chính thức, không cài đè tùy tiện.

Plugin cần `frser-sqlite-datasource`. Kiểm tra Administration > Plugins (hoặc
Connections > Data sources). Nếu đã hoạt động, dùng phiên bản hiện có. Nếu thiếu,
chọn phiên bản tương thích từ catalog https://grafana.com/grafana/plugins/frser-sqlite-datasource/ .
Repo dùng 4.0.6; không tự ép downgrade. Với CLI mới và phiên bản đã được xác nhận:

```powershell
& "$GrafanaHome\bin\grafana.exe" cli --homepath "$GrafanaHome" plugins install frser-sqlite-datasource
```

Khởi động lại chỉ Grafana nếu phải cài plugin. Nếu cần cài Grafana từ đầu, dùng
trang tải chính thức https://grafana.com/grafana/download?platform=windows .
Giữ local/private, dùng tài khoản quản trị hiện có. Không bật anonymous hay tăng
attach limit; không cấp quyền rộng vào thư mục backup. SQLite datasource đọc file
trên máy chạy Grafana, không phải máy trình duyệt.

## 4. Tạo datasource mới, không đặt Default

Connections > Data sources > Add new data source > SQLite.

| Name | Path |
|---|---|
| KLTN_Phase6_Demo | D:/Study/KLTN/backups/phase5/demo_20261212_020656/review/working.sqlite3 |
| KLTN_Phase6_Normal900 | D:/Study/KLTN/backups/phase5/normal900_20261212_020730/working.sqlite3 |

Path Options: `mode=ro` (giữ query_only mặc định của plugin), Attach Limit: 0.
Không đổi datasource cũ, không tick Default. Save & test từng nguồn.
Nếu plugin UI khác, tìm Path và Path Options tương ứng hoặc gửi ảnh cấu hình đã
che thông tin nhạy cảm. Nếu không truy cập được file, kiểm tra quyền của tài
khoản chạy Grafana và sidecars WAL/SHM. Không đổi sang read-write để sửa lỗi.

## 5. Import dashboard và kiểm tra lịch sử

Dashboards > New > Import > Upload JSON. Chọn file, ánh xạ đúng datasource mới,
folder tùy chọn `KLTN Phase 6`. Chọn Import. Không ghi đè UID dashboard cũ.

- `phase6_demo.json` -> KLTN_Phase6_Demo; time picker 11/12/2026 07:00–09:00 VN
  (00:00–02:00 UTC).
- `phase6_normal900.json` -> KLTN_Phase6_Normal900; 11/12/2026 23:15–23:45 VN
  (16:15–16:45 UTC).

Dashboard timezone Asia/Ho_Chi_Minh. Nếu picker reset, chọn absolute time tương
ứng. Với bảng ghi UTC, thời gian được ghi nhãn UTC; các trục biểu đồ hiển thị
múi giờ Việt Nam. Query dùng epoch giây và `timeColumns=['time']`. Time picker
`$__from/$__to` là mili giây, chia 1000.0; khoảng kết thúc loại trừ. Format as
Time series cho panel đồ thị, time formatted columns `time`. Nếu query editor
cần chọn lại, đặt như vậy rồi Run query. Không nhân timestamp với 1000.

Mong đợi demo: bảng chất lượng 8/5/2/1, 5 giá trị công suất đủ coverage
[1000,1000,200,200,0] W, các khoảng không đủ là NULL. Coverage
[100,80,79.888889,0,100,99.888889,79.777778,100] %. Khoảng 07:15 VN: quan sát
0.2 kWh, ngoại suy 0.25 kWh. Khoảng rỗng điện năng chart NULL, khoảng cuối 0 W
là dữ liệu thật sự bằng 0 trong fixture. Không nối qua khoảng thiếu.

Mong đợi normal900: 2/0/2/0; 61.777778% và 38.222222%; không có điểm accepted
power; biểu đồ công suất 1 giây vẫn có dữ liệu. Điện năng danh định quan sát vẫn
có, ngoại suy chỉ vẽ ở khoảng accepted nên trống. Không sửa timestamp để ép đạt.
Cả hai chưa có forecasts: No data là đúng, không phải lỗi kết nối.

Dùng panel menu > Inspect > Data (hoặc Query inspector) kiểm tra từng bảng/đồ thị.
Đây là kiểm thử plugin/Grafana thật, không được thay bằng kết quả SQL Python.

## 6. Kiểm thử refresh trực tiếp từ MQTT (không động tới database chính)

Chuẩn bị ba cửa sổ: Subscriber, Simulator và Grafana. Không chạy simulator/ingest
thử nghiệm khác cùng topic trong bài test. Giữ Broker hiện tại ở localhost.

Terminal 1:

```powershell
python ingest_v3.py --run grafana_live120
```

Dùng tên mới nếu run đã tồn tại, không xóa database cũ. Đợi READY và lấy nguyên
đường dẫn `Trial DB:`. Tạo datasource `KLTN_Phase6_Live120` với chính đường dẫn đó
(không mặc định LOCALAPPDATA do Python Microsoft Store có thể chuyển hướng).
Path Options mode=ro, Attach Limit 0, Save & test. Import `phase6_live.json` vào
nguồn này. Chọn Last 5 minutes và refresh 5s. Ban đầu có thể No data.

Terminal 2 (chỉ bắt đầu sau khi dashboard sẵn sàng):

```powershell
python simulator_v2.py --count 120 --seed 42
```

Quan sát điện áp, dòng, công suất, e, timestamp và số mẫu tăng khi Simulator đang
chạy. Ghi nhận ít nhất hai lần refresh có timestamp/số mẫu khác nhau. Tuổi mẫu
mới nhất là thời gian so với đồng hồ hiện tại, không phải độ trễ end-to-end.
Sau khi 120 mẫu kết thúc, chờ Subscriber nhận xong và nhấn Ctrl+C ở Terminal 1.
Presence có thể chuyển offline; tuổi mẫu tăng. Nếu mở lại sau 5 phút, time picker
Last 5 minutes sẽ không còn mẫu; chọn range tuyệt đối theo giờ chạy.

Terminal kiểm tra (điền đúng path log):

```powershell
$liveDb = Read-Host 'Paste full Trial DB path (without quotes)'
python phase6_grafana.py check --profile live --db "$liveDb" --expected 120
```

Mong đợi clean 120, một boot seq 0..119, accepted 120, 12 SQL queries OK. Nếu số
điểm 1 giây không đủ 120, báo log; không ép timestamp. Đếm theo cửa sổ live có
thể khác nếu bạn chọn một phần phiên. Bài này kiểm tra refresh/read-only khi
Ingest ghi WAL, không kiểm chứng MQTT QoS cho phần cứng hoặc EXP-05 latency.
Không chạy `scheduler.py` cho database này; chưa có aggregate live trong bài thử.

## 7. Lỗi thường gặp

- `No data` tất cả panel: kiểm tra đúng datasource, time range, đúng device/profile.
- `no such table: telemetry_15min_v5`: trỏ nhầm DB chưa chạy Phase 5; không sửa schema
  gốc; chọn working copy đúng. Live không yêu cầu view V5.
- Biểu đồ lệch 7 giờ: giữ epoch UTC, dashboard timezone Asia/Ho_Chi_Minh; không cộng
  25200s trong SQL.
- Thời gian hiển thị xa tương lai hoặc lỗi time: trả epoch giây, time formatted
  columns `time`, format Time series. Dùng Query inspector kiểm tra SQL đã nội suy.
- `database is locked` / unable to open: kiểm tra file và tài khoản Grafana, WAL/SHM,
  không tự xóa sidecar, không sửa production DB.
- Không có plugin: xác nhận phiên bản, cài plugin tương thích, restart Grafana.
- Normal900 accepted 0 hoặc forecast No data: là kết quả dự kiến.

## 8. Tiêu chí và kết quả cần gửi

1. 5 tests OK và 2 kết quả SQL check lịch sử.
2. Phiên bản Grafana/plugin thực tế, Save & test thành công từng datasource.
3. Ảnh hoặc dữ liệu Inspect của demo (8/5/2/1 và chart coverage/accepted power),
   normal900 (2/0/2/0, chart raw vẫn có mẫu), time range đúng.
4. Hai mốc refresh live có dữ liệu tăng, kết quả Simulator 120 và SQL check live.
5. Không chỉnh datasource/DB chính, không giả lập dự báo như kết quả ML thật.

Chưa chuyển Giai đoạn 7 trước khi xác nhận plugin/UI. Chỉ SQL test đã chạy ở môi
trường phát triển, chưa chạy Grafana Windows; không có chứng nhận latency, độ
chính xác cảm biến hoặc dữ liệu thật. Dashboard kiểm thử không tự được App nhúng.

Tham khảo:
- https://github.com/vinh7224/KLTN_App/tree/main/energy-system/grafana
- https://grafana.com/grafana/plugins/frser-sqlite-datasource/
- https://github.com/fr-ser/grafana-sqlite-datasource/blob/main/docs/examples.md
- https://grafana.com/docs/grafana/latest/visualizations/dashboards/build-dashboards/import-dashboards/
