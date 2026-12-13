# CẨM NANG KIỂM THỬ KLTN_APP — TOÀN BỘ PHASE 1–8

**Đề tài:** Thiết kế hệ thống thu thập, phân tích và dự báo nhu cầu sử dụng điện năng thông minh dựa trên IoT và Machine Learning.

**Nền tảng:** ESP32 + PZEM-004T · Mosquitto MQTT · Python/FastAPI · SQLite WAL · Grafana · Expo React Native · Seasonal Naive/ARIMA/XGBoost.

**Phiên bản tài liệu:** 12/12/2026 — cẩm nang độc lập, không thay thế `cam_nang_test_app.md` cũ.

**Mã nguồn đối chiếu:** [vinh7224/KLTN_App — main, commit 0c6b028](https://github.com/vinh7224/KLTN_App/tree/0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6). Các lệnh bên dưới sử dụng các file đã có trong repository này và các workspace kiểm thử đã được tạo trên máy Windows của bạn. Không sửa hoặc commit mã lên GitHub trong lần soạn tài liệu này.

> **Cách sử dụng:** Đọc mục A và B trước. Nếu mục tiêu hiện tại chỉ là bật App/Grafana để xem dữ liệu, dùng mục C (khởi động nhanh bằng Phase 8) và mục 8.4–8.5. Không phải chạy lại Phase 1–7 mỗi lần mở App. Nếu nghiệm thu đồ án hoặc kiểm thử hồi quy, chạy theo từng phase từ mục 1 đến mục 8, lưu log và xác nhận tiêu chí tương ứng.
>
> **An toàn:** Các thử nghiệm mô phỏng không cần cấp 220 V cho PCB. Phase 8 là môi trường giám sát, không gửi lệnh đóng/ngắt relay hoặc thay đổi ngưỡng bảo vệ ESP32. Chỉ thực hiện kiểm thử phần cứng khi người phụ trách phần cứng xác nhận điều kiện an toàn. Không coi DRC 0 lỗi, phần mềm PASS hoặc bản tin MQTT đúng cấu trúc là chứng nhận an toàn điện.

## Mục lục

- [A. Kiến trúc và quy ước chung](#a-kien-truc)
- [B. Chuẩn bị Windows, file và trạng thái nghiệm thu](#b-chuan-bi)
- [C. Quick Start — chạy App/Grafana với Phase 8](#c-quick-start)
- [1. Phase 1 — Môi trường và MQTT Broker](#phase-1)
- [2. Phase 2 — MQTT Simulator](#phase-2)
- [3. Phase 3 — Subscriber và Data Pipeline](#phase-3)
- [4. Phase 4 — SQLite, backup và schema](#phase-4)
- [5. Phase 5 — Tổng hợp công suất 15 phút](#phase-5)
- [6. Phase 6 — Grafana](#phase-6)
- [7. Phase 7 — Machine Learning](#phase-7)
- [8. Phase 8 — Tích hợp App/Grafana và ESP32](#phase-8)
- [D. Kiểm thử từng màn hình ứng dụng](#d-kiem-thu-app)
- [E. Xử lý sự cố](#e-xu-ly-su-co)
- [F. Bảng nghiệm thu và bằng chứng](#f-nghiem-thu)
- [G. Nguồn đối chiếu và giới hạn](#g-nguon)

<a id="a-kien-truc"></a>
## A. KIẾN TRÚC VÀ QUY ƯỚC CHUNG

### A.1. Luồng kiểm thử thống nhất

```text
Simulator V2 (1 Hz)          ESP32 / PZEM-004T
source=simulation             source=unverified khi chưa xác minh nguồn đo
        |                                 |
        +---------- Mosquitto :1883 -------+
                          |
                   ingest_v8.py
                   pipeline_v8.py
                          |
       +------------------+-------------------+
       |              working.sqlite3         |
       | raw_samples / rx_log / clean_samples |
       | phase5_slot_quality / agg_15min      |
       | forecasts / forecast_metrics        |
       | phase8_meta / phase8_runtime         |
       +-----------+----------------+---------+
                   |                |
          scheduler_v8.py           |
             aggregate_v5.py        |
          forecast_v8.py + V7       |
                   |                |
              api_v8.py         Grafana :3000
               :8008           SQLite read-only
                   |                |
               App Expo        Dashboard p8-...
```

Phase 3–7 có các runner kiểm thử độc lập. Phase 8 phối hợp những thành phần đã kiểm thử trong một workspace riêng. API, receiver, scheduler và datasource phải đọc/ghi đúng `working.sqlite3` thuộc workspace đó.

### A.2. Phân biệt hệ thống cũ và hệ thống mới

| Nội dung | Hệ thống cũ trong cẩm nang ngày 08/11/2026 | Luồng Phase 8 |
|---|---|---|
| Khởi động | `start_all.ps1` | `phase8.py serve --workspace ...` |
| Giả lập | `mock_esp32.py`, `mock_db.py` | `simulator_v2.py` thông qua `phase8.py simulate` |
| Nhận và xử lý | `ingest.py` | `ingest_v8.py` / `pipeline_v8.py` (tái sử dụng validator V3) |
| Tổng hợp | `aggregate.py` | `aggregate_v5.py` / `scheduler_v8.py` |
| SQLite | `energy.db` | `working.sqlite3` trong workspace được chỉ định |
| Dự báo | `forecast.py` / dữ liệu mock | `forecast_v7.py` / `forecast_v8.py` |
| API | `http://127.0.0.1:8000` | `http://127.0.0.1:8008` (simulation) |
| Grafana | `kltn-smart-energy-v1` | UID `p8-` + định danh riêng của workspace |
| Relay | API cũ có điều khiển | API Phase 8 chỉ giám sát; POST relay/config bị chặn |

**Không trộn hai luồng.** Script `start_all.ps1` vẫn chạy backend cũ và scheduler cũ có tác vụ xóa raw theo tuổi dữ liệu. Không dùng script này để bật Phase 8 hoặc chỉ để bật Grafana. `mock_db.py` tạo lịch sử/dự báo/metrics minh họa, không phải kết quả nghiên cứu ML đã đánh giá. Không nạp dữ liệu mock vào workspace nghiên cứu.

### A.3. Giao thức, đơn vị và nguồn dữ liệu

| Trường | Ý nghĩa |
|---|---|
| `id` | Device ID, khớp topic |
| `boot`, `seq` | Định danh phiên khởi động và số thứ tự; uint32 |
| `ts` | Epoch UTC nguyên, đơn vị giây |
| `v`, `i`, `p`, `e`, `f`, `pf` | V, A, W, kWh, Hz, hệ số công suất |
| `relay_state` | 0 hoặc 1; giá trị bản tin không tự chứng minh tiếp điểm vật lý |
| `is_simulated` | `true` trên topic simulation |
| `err: 1` | Bản tin lỗi cảm biến firmware, không tạo mẫu đo hợp lệ |

Ví dụ JSON **mô phỏng**, không phải số đo thực tế; khi phát thật simulator tự sinh timestamp hiện tại:

```json
{
  "id": "esp32_sim_01",
  "boot": 123,
  "seq": 0,
  "ts": 1797000000,
  "v": 220.0,
  "i": 1.0,
  "p": 209.0,
  "e": 0.0,
  "f": 50.0,
  "pf": 0.95,
  "relay_state": 1,
  "is_simulated": true
}
```

| Luồng | Topic / nguồn |
|---|---|
| Phase 1 | `energy/diagnostics/phase1/<test-id>`; kiểm tra publish/subscribe |
| Simulation V2–V8 | `energy/diagnostics/phase2/esp32_sim_01/samples`, `/presence`; QoS 1, `simulation` |
| Firmware | `energy/esp32-01/telemetry`, `energy/esp32-01/status`, `energy/esp32-01/relay/state`; telemetry hiện publish QoS 0 |
| ML demo | `synthetic_aggregate_fixture`; chuỗi 15 phút do phần mềm tạo, không có bản tin MQTT |
| Legacy/hardware chưa xác minh | `unverified`; không tự đổi nhãn thành `real` |

Lưu UTC trong database, chỉ đổi sang giờ Việt Nam UTC+7 ở giao diện/báo cáo. Không cộng 7 giờ vào timestamp lưu trữ. MQTT QoS 1 không đảm bảo exactly-once ở tầng ứng dụng; dùng khóa `(device_id, boot, seq)` để chống ghi trùng. PUBACK của publisher chỉ chứng minh broker đã ACK, không chứng minh subscriber đã ghi DB hoặc dashboard đã nhìn thấy dữ liệu.

### A.4. Các cổng và profile

| Dịch vụ | Địa chỉ thử nghiệm |
|---|---|
| Broker MQTT | `127.0.0.1:1883` trên PC |
| Expo web | Thường `http://localhost:8081`; kiểm tra URL thực tế terminal in |
| Grafana | `http://127.0.0.1:3000` |
| Phase 8 simulation | `http://127.0.0.1:8008/health` |
| Phase 8 review | `http://127.0.0.1:8009/health` |
| Phase 8 hardware | `http://127.0.0.1:8010/health` (quy ước cẩm nang này) |

Chế độ `simulation` để thử live; `review` để xem lại kết quả ML đã có; `hardware` để nhận ESP32 thật với nhãn `unverified` cho đến khi xác minh. Không cho App dùng token của workspace khác.

<a id="b-chuan-bi"></a>
## B. CHUẨN BỊ WINDOWS, FILE VÀ TRẠNG THÁI NGHIỆM THU

### B.1. Thư mục và nguyên tắc chạy PowerShell

```text
D:\Study\KLTN\App\
├── cam_nang_test_app.md             (cẩm nang cũ, giữ nguyên)
├── app\                            (Expo React Native)
└── energy-system\
    ├── backend\
    │   ├── .venv\
    │   ├── db\schema.sql
    │   ├── simulator_v2.py
    │   ├── pipeline_v3.py / ingest_v3.py
    │   ├── db_phase4.py
    │   ├── aggregate_v5.py / phase5.py
    │   ├── phase6_grafana.py / phase6_*.json
    │   ├── forecast_v7.py / verify_phase7.py
    │   ├── phase8.py / phase8_common.py
    │   ├── pipeline_v8.py / ingest_v8.py
    │   ├── scheduler_v8.py / forecast_v8.py
    │   ├── api_v8.py / grafana_v8.py
    │   └── test_*.py
    ├── firmware\
    ├── grafana\
    └── mosquitto\

D:\Study\KLTN\backups\
├── phase3\                       (bản backup nguồn Phase 3 cho Phase 4)
├── phase4\                       (snapshot / working)
├── phase5\                       (workspace tổng hợp)
├── phase7\                       (artifact ML)
└── phase8\
    ├── active_simulation.txt     (đường dẫn workspace đang sử dụng)
    └── live_<timestamp>\
        ├── phase8.json
        ├── working.sqlite3
        ├── phase8_dashboard.json
        ├── api_secret.txt        (KHÔNG chia sẻ)
        └── các file log / artifact / backup
```

Workspace Phase 3 do `ingest_v3.py` tạo thực tế nằm dưới `LOCALAPPDATA\KLTN\phase3` theo môi trường của Python. **Lấy đúng `Trial DB:` từ log**, không đoán đường dẫn. `db_phase4.py` ở commit hiện tại lại đọc nguồn Phase 3 từ `D:\Study\KLTN\backups\phase3`, nên mục 3.4 có bước chuyển bản backup nhất quán.

Mỗi terminal backend mới, chạy khối chuẩn bị sau một lần. Các ví dụ bên dưới dùng `KPython` để luôn chạy đúng Python trong `.venv` và dừng khối lệnh khi Python trả mã lỗi. Đây là hàm PowerShell trong phiên terminal, không phải file mới của repo. Các khối nhiều lệnh được bao bởi `. { ... }` để chạy trong một khối và giữ biến/hàm cho bước tiếp theo; sao chép cả khối, không bỏ dấu ngoặc.

```powershell
. {
    Set-Location -LiteralPath 'D:\Study\KLTN\App\energy-system\backend'
    $ErrorActionPreference = 'Stop'
    $py = Join-Path (Get-Location).Path '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $py -PathType Leaf)) { throw 'Missing backend .venv' }
    function KPython {
        & $py @args
        if ($LASTEXITCODE -ne 0) { throw "Python failed: exit $LASTEXITCODE" }
    }
    KPython --version
}
```

Không sao chép dấu `PS ...>` hay `>>`. Nếu đang ở dòng chờ `>>` do câu lệnh dở, nhấn Ctrl+C. Không cần Activate.ps1 khi dùng trực tiếp `$py`. Nếu sử dụng `python` thay cho `KPython`, hãy kích hoạt đúng `.venv` và kiểm tra `$LASTEXITCODE` sau từng bước.

### B.2. File cần có và phân biệt JSON

```powershell
. {
    Get-ChildItem -Name phase8*.py, *_v8.py, test_*v8.py, test_phase8_workflow.py
    Get-ChildItem -Name phase6*.json
    Get-ChildItem -Name forecast_v7.py, verify_phase7.py, test_forecast_v7.py
}
```

`INSPECTED_SOURCES_PHASE8.json` và `RELEASE_MANIFEST_PHASE8.json` (nếu có trong gói phát hành) là metadata, không phải dashboard Grafana. `phase8_dashboard.json` được tạo trong workspace bởi `phase8.py init` và `phase8.py grafana`; không nhất thiết có trong backend hoặc GitHub.

### B.3. Trạng thái đã xác nhận theo log trong cuộc trao đổi

| Phase | Bằng chứng đã có | Trạng thái |
|---|---|---|
| 1 | Môi trường, MQTT publish/subscribe; pip check OK | Đạt phạm vi môi trường |
| 2 | 60/60, 900/900; kiểm tra năng lượng, lỗi và reconnect | Đạt phạm vi mô phỏng |
| 3 | Luồng V3, normal900 có 900 clean/902 raw/902 RX; thử lỗi và reboot | Đạt phạm vi mô phỏng |
| 4 | 4 test OK; backup/audit, SQLite 3.55.0 | Đạt kiểm tra bản sao |
| 5 | 22 test OK; demo 8 khoảng, 5 đạt/2 thiếu/1 rỗng | Đạt thuật toán và kiểm thử mô phỏng |
| 6 | Có bộ SQL/test/dashboard; chưa có bằng chứng UI đầy đủ | Chưa chốt Grafana Windows/live |
| 7 | Windows 9/9 test, EXPERIMENT PASSED, VERIFY PASSED, 288 forecasts | Đạt trên fixture tổng hợp |
| 8 | Bộ phát hành báo 56/56 test tại môi trường phát triển; user báo Grafana chưa thay đổi | Đang nghiệm thu Windows/App/Grafana, chưa xác nhận ESP32 |

Bảng này không khẳng định tất cả bài kiểm thử hiện còn PASS sau mọi lần cập nhật. Chạy hồi quy khi sửa mã, đổi môi trường hoặc cần nghiệm thu lại. Các số liệu phần cứng, độ trễ EXP-05 và chất lượng dự báo thực tế chưa có bằng chứng trong tài liệu này.

<a id="c-quick-start"></a>
## C. QUICK START — CHẠY APP VÀ GRAFANA MỖI NGÀY

Chỉ dùng quick start nếu đã có workspace Phase 8, tài khoản API và Grafana đã được cấu hình. Nếu chưa có workspace, thực hiện mục 8.2 trước. Không chạy lại `init` trên thư mục đã tồn tại.

### C.1. Terminal 1 — Khởi động backend đã tích hợp

Sau khối chuẩn bị B.1:

```powershell
. {
    $active = 'D:\Study\KLTN\backups\phase8\active_simulation.txt'
    if (-not (Test-Path -LiteralPath $active -PathType Leaf)) { throw 'Create a workspace in section 8.2 first' }
    $phase8Work = (Get-Content -LiteralPath $active -Raw).Trim()
    KPython phase8.py serve --workspace "$phase8Work" --host 127.0.0.1 --port 8008
}
```

Nhập mật khẩu MQTT thực tế khi được hỏi. Giữ terminal này chạy; cần thấy `READY` và Uvicorn hoạt động. Nếu đã có stack chạy, không mở bản thứ hai. Mở terminal khác kiểm tra:

```powershell
Invoke-RestMethod 'http://127.0.0.1:8008/health' | ConvertTo-Json
```

### C.2. Terminal 2 — Mở App Expo

```powershell
. {
    Set-Location -LiteralPath 'D:\Study\KLTN\App\app'
    npm run web
}
```

Dùng URL trình duyệt do Expo in. Nếu chưa có dependencies, kiểm tra Node/npm và lockfile trước khi cài; dùng `npm ci` nếu repo có package-lock phù hợp. Trong App, nhập server `http://127.0.0.1:8008`, đăng nhập bằng `phase8_viewer` và mật khẩu đã tạo. Bật giám sát. Không dùng tài khoản/token mặc định từ cẩm nang cũ nếu không thuộc workspace hiện tại.

### C.3. Mở dashboard đúng UID — không dùng tab Grafana cũ trong App

Terminal backend khác, sau B.1:

```powershell
. {
    $phase8Work = (Get-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_simulation.txt' -Raw).Trim()
    KPython phase8.py report --workspace "$phase8Work"
    if (-not (Test-Path -LiteralPath (Join-Path $phase8Work 'phase8_dashboard.json'))) {
        KPython phase8.py grafana --workspace "$phase8Work"
    }
    $d = Get-Content -LiteralPath (Join-Path $phase8Work 'phase8_dashboard.json') -Raw | ConvertFrom-Json
    Write-Host "Database: $(Join-Path $phase8Work 'working.sqlite3')"
    Write-Host "Dashboard UID: $($d.uid)"
    Start-Process "http://127.0.0.1:3000/d/$($d.uid)?from=now-5m&to=now&refresh=5s"
}
```

Nếu Grafana báo không tìm thấy dashboard, import file theo mục 8.4. Nếu Grafana chưa chạy, xem mục 6.2. App hiện vẫn hardcode UID `kltn-smart-energy-v1` ở `grafana.tsx` và `settings.tsx`; mở URL Phase 8 trực tiếp như trên để tránh nhầm. Chỉ thay đổi địa chỉ API trong App không tự đổi UID này.

### C.4. Terminal 3 — Phát dữ liệu liên tục

Sau khi App và Grafana sẵn sàng, mở terminal backend, chạy B.1 rồi:

```powershell
. {
    $phase8Work = (Get-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_simulation.txt' -Raw).Trim()
    KPython phase8.py simulate --workspace "$phase8Work" --count 0 --seed 42
}
```

Nhập mật khẩu MQTT nếu hỏi. `--count 0` là phát liên tục, Ctrl+C để dừng; chỉ chạy một simulator. Nếu muốn test có điểm kết thúc, thay bằng `--count 120` (khoảng 2 phút). Giữ receiver chạy và quan sát các giá trị V/A/W/kWh/PF/Hz, timestamp, số mẫu. Trên Grafana chọn Last 5 minutes, refresh 5s. Sau khi dừng phát, timestamp ngừng tăng là đúng; không phải lỗi dashboard.

### C.5. Tắt đúng thứ tự

Dừng simulator bằng Ctrl+C, để receiver xử lý bản tin cuối. Dùng `phase8.py report` và `phase8.py backup` với đúng workspace nếu cần lưu kết quả. Dừng `serve` bằng Ctrl+C. Không xóa `working.sqlite3`, `-wal` hoặc `-shm`. Giữ Mosquitto/Grafana service nếu các dịch vụ đang được dùng; không tắt nhầm phiên làm việc khác.

---

<a id="phase-1"></a>
## 1. PHASE 1 — KIỂM TRA MÔI TRƯỜNG PYTHON VÀ MQTT BROKER

**Mục tiêu:** Kiểm tra đúng `.venv`, Python 64-bit, SQLite, dependency, cổng MQTT và xác thực publish/subscribe thực tế. File: `check_environment.py`, `test_mqtt_connection.py`, `requirements.txt`, `requirements-lock.txt`.

### 1.1. Kiểm tra môi trường đã có

Chạy B.1, rồi:

```powershell
. {
    KPython -c "import sys,sqlite3,struct; print(sys.executable); print(sys.version); print('bits',struct.calcsize('P')*8); print('SQLite',sqlite3.sqlite_version)"
    KPython -m pip --version
    KPython -m pip check
    KPython check_environment.py
    Get-Service -Name '*mosquitto*' -ErrorAction SilentlyContinue
    Test-NetConnection 127.0.0.1 -Port 1883
    Get-NetTCPConnection -State Listen -LocalPort 1883 -ErrorAction SilentlyContinue
}
```

Môi trường chạy Phase 7 thành công trên máy bạn: Python 3.13.17 AMD64, SQLite 3.55.0, NumPy 2.5.5, SciPy 1.18.1, statsmodels 0.15.0, XGBoost 3.4.1. `pip check` không báo lỗi. Đây là mốc thực tế ngày 12/12/2026, không phải yêu cầu ép tất cả máy dùng đúng phiên bản đó. Nếu thiếu thư viện, cài riêng dependency thiếu bằng Python trong `.venv`, kiểm tra lại. `check_environment.py` còn kiểm tra pandas, scikit-learn và các thư viện API; không coi `requirements.txt` là danh sách khóa phiên bản đầy đủ.

Nếu cài mới hoàn toàn, chọn phiên bản Python tương thích, tạo `.venv`, kiểm tra lockfile và requirements trước khi cài. Không xóa môi trường đang hoạt động để thử sửa lỗi nhỏ. Ưu tiên bản SQLite đã được kiểm thử (3.55.0 trên máy bạn); không hạ SQLite chỉ để giống máy phát triển.

### 1.2. Kiểm tra MQTT thực sự

```powershell
KPython test_mqtt_connection.py
```

Nhập mật khẩu MQTT tài khoản `backend` hiện đang cấu hình trong Mosquitto. Script dùng topic chẩn đoán riêng và QoS 1, chờ CONNACK, SUBACK, PUBACK và bản tin nhận được, đối chiếu nội dung payload.

**Kỳ vọng:** `RESULT: BASIC ENVIRONMENT CHECK PASSED`, `No broken requirements found`, `RESULT: MQTT TEST PASSED`. Kiểm tra cả log vì script môi trường có thể in FAIL; riêng cổng TCP mở chưa chứng minh xác thực MQTT.

**Lỗi:** `ModuleNotFoundError` → kiểm tra đúng interpreter; `Connection refused` → kiểm tra service/listener; `Not authorized` → mật khẩu và ACL; cổng 1883 đã bị chiếm → xác định process đang chạy, không khởi động broker thứ hai. Không bật anonymous để bỏ qua lỗi.

**Điều kiện PASS:** Import thư viện, SQLite test, pip check, MQTT topic/payload đều đạt. Lưu phiên bản, log và trạng thái broker. Chưa kiểm tra phần cứng hoặc bảo mật triển khai LAN.

<a id="phase-2"></a>
## 2. PHASE 2 — XÂY DỰNG VÀ KIỂM THỬ MQTT SIMULATOR

**Mục tiêu:** Phát dữ liệu hợp lệ 1 Hz, có nhãn mô phỏng, bộ đếm năng lượng và kiểm tra mất kết nối. File `simulator_v2.py`, `test_simulator.py`, `test_simulator_energy.py`, `test_simulator_faults.py`.

### 2.1. Kiểm tra 60 mẫu, sau đó 900 mẫu

Mở hai terminal backend, mỗi terminal chạy B.1. Không chạy simulator khác cùng topic trong bài test.

Terminal nhận (chạy trước, nhập mật khẩu và xác nhận đã subscribe):

```powershell
KPython test_simulator.py --count 60 --timeout 180
```

Terminal phát:

```powershell
KPython simulator_v2.py --count 60 --seed 42
```

Kỳ vọng publisher Generated/PUBACK = 60/60, offline skipped = 0, uncertain = 0. Receiver báo Unique received 60, Missing 0, Duplicates 0, Errors 0, RESULT: PASS. `test_simulator.py` in trạng thái PASS/FAIL; phải đọc kết quả, không chỉ nhìn exit code.

Lặp riêng với 900 mẫu (khoảng 15 phút):

```powershell
# Terminal nhận
KPython test_simulator.py --count 900 --timeout 1200
```

```powershell
# Terminal phát, sau khi terminal nhận đã sẵn sàng
KPython simulator_v2.py --count 900 --seed 42
```

Mỗi lần chạy có `boot` mới, `seq` bắt đầu 0. Không cộng bộ đếm e của hai boot thành một đồng hồ đo liên tục nếu chưa định nghĩa cách xử lý reset.

### 2.2. Kiểm tra công thức năng lượng

```powershell
KPython test_simulator_energy.py
```

Test tạo 900 mẫu cố định và đối chiếu tích lũy kWh, với công thức danh định `E = sum(P × dt)/3_600_000` (P: W, dt: s). Kỳ vọng `RESULT: ENERGY TEST PASSED`. Không nhầm W với Wh/kWh.

### 2.3. Bản tin lỗi và gián đoạn

`test_simulator_faults.py` phát dữ liệu lỗi có chủ đích. Chạy riêng trên broker mô phỏng và receiver thử nghiệm Phase 3 (mục 3.3); không phát vào phiên smoke test đang đếm 60/900. Kết quả `FAULT INJECTION COMPLETED` chỉ xác nhận script đã gửi, cần đối chiếu phân loại bên nhận.

Thử reconnect trên broker cô lập không điều khiển phần cứng: ghi mốc mất/kết nối lại, generated/PUBACK/offline skipped/uncertain. Có thể dùng lượt 120 mẫu; khôi phục kết nối trước khi kết thúc. Nếu có skipped/uncertain, simulator trả mã lỗi theo thiết kế. Đây là kết quả cần phân tích trong test gián đoạn, không chỉnh số liệu để báo PASS. Không chủ động dừng broker đang phục vụ tải điện thật.

Kết quả đã báo trước đây: normal 60/60 và 900/900; một lượt reconnect 120 generated, 99 ACK, 21 skipped. Đó là log mô phỏng, không phải tỷ lệ mất gói của ESP32.

**Điều kiện PASS:** Lượt bình thường nhận đủ mẫu duy nhất, dữ liệu đúng miền, chu kỳ khoảng 1 giây; kiểm tra năng lượng đạt; test lỗi/reconnect có log phân biệt mẫu đã ACK và bỏ qua. Không khẳng định hệ thống không bao giờ mất bản tin.

<a id="phase-3"></a>
## 3. PHASE 3 — MQTT SUBSCRIBER VÀ DATA PIPELINE

**Mục tiêu:** Parse/validate, lưu raw và RX log, chống trùng, rollback khi lỗi, giữ dữ liệu qua reboot. File `pipeline_v3.py`, `ingest_v3.py`, `report_pipeline_v3.py`, `test_pipeline_v3.py`, `test_pipeline_extended.py`.

### 3.1. Quy tắc pipeline V3

- Chỉ nhận route chẩn đoán simulation; firmware route chưa được bật ở V3.
- Kiểm tra device ID khớp topic, JSON/kiểu dữ liệu, timestamp, miền vật lý (V, I, P, E, f, PF), simulation marker, bản tin retained telemetry.
- Timestamp cũ hơn 24 giờ hoặc tương lai quá 30 giây bị từ chối theo validator hiện hành.
- Raw và `rx_log` được lưu trong cùng transaction với clean (nếu hợp lệ). ACK của subscriber QoS > 0 thực hiện sau khi ghi thành công.
- Trùng khóa và cùng giá trị: duplicate; cùng khóa khác giá trị: conflict. Không thêm dòng clean. Sensor error/invalid không biến thành 0 W.
- `gap_hint` là dấu hiệu khoảng trống seq, không phải tỷ lệ mất gói cuối cùng. `out_of_order` hỗ trợ phát hiện đến muộn.

### 3.2. Chạy unit test và kiểm tra 900 mẫu

```powershell
KPython -m unittest -v test_pipeline_v3
```

Kỳ vọng tất cả 7 test group của file hiện tại OK. Một số group có nhiều subtest trường hợp lỗi. Không dùng số group để suy diễn số mẫu vật lý đã thử.

Terminal 1, chọn tên run mới để không cộng vào lần cũ. Lưu tên run chia sẻ giữa hai terminal:

```powershell
. {
    $run3 = "normal900_$(Get-Date -Format yyyyMMdd_HHmmss)"
    $base3 = 'D:\Study\KLTN\backups\phase3'
    New-Item -ItemType Directory -Path $base3 -Force | Out-Null
    Set-Content -LiteralPath (Join-Path $base3 'active_run.txt') -Value $run3 -Encoding utf8
    KPython ingest_v3.py --run "$run3"
}
```

Ghi nguyên đường dẫn `Trial DB:`. Đợi `READY` rồi mở Terminal 2 (B.1):

```powershell
KPython simulator_v2.py --count 900 --seed 42
```

Sau khi publisher kết thúc và receiver xử lý xong, Ctrl+C receiver. Terminal kiểm tra (B.1):

```powershell
. {
    $run3 = (Get-Content -LiteralPath 'D:\Study\KLTN\backups\phase3\active_run.txt' -Raw).Trim()
    KPython report_pipeline_v3.py --run "$run3"
}
```

Kỳ vọng 900 clean, mỗi key duy nhất, integrity ok, không invalid/conflict trong lượt bình thường. Raw/RX có thể lớn hơn clean do presence (lượt đã nghiệm thu: 902/902 raw/RX, 900 clean, seq 0–899). Retained presence có thể làm chênh số raw giữa lượt chạy, không ép đúng 902 cho mọi lần mới.

### 3.3. Kiểm thử lỗi, restart và đến muộn

Tạo run khác, ví dụ `faults_<timestamp>` bằng `ingest_v3.py --run ...` (terminal 1); sau READY chạy từng bài riêng, không trộn với normal900:

```powershell
. {
    KPython test_simulator_faults.py
    KPython test_pipeline_extended.py
}
```

Tùy bài, đối chiếu dòng Expected do script in với outcome và detail trong report; kiểm tra duplicate/conflict không làm tăng clean, dữ liệu sai bị ghi log, gap/out_of_order được nhận diện. Kiểm tra restart bằng cách dừng subscriber, mở lại đúng cùng run, phát thêm một lượt; số hàng cũ vẫn giữ, boot mới không bị coi là trùng boot cũ. Unit test còn tiêm lỗi SQLite để kiểm tra rollback; không cần tạo trigger lỗi trên database của người dùng.

### 3.4. Chuẩn bị nguồn Phase 4 bằng SQLite backup API

Chỉ cần bước này khi tạo nguồn mới. `db_phase4.py` hiện tìm nguồn `--phase3-run` tại `D:\Study\KLTN\backups\phase3\<run>.sqlite3`, trong khi V3 dùng LOCALAPPDATA. Dùng helper backup đã có, không copy file DB đang ghi bằng Explorer.

```powershell
. {
    $base3 = 'D:\Study\KLTN\backups\phase3'
    New-Item -ItemType Directory -Path $base3 -Force | Out-Null
    $run3 = (Get-Content -LiteralPath (Join-Path $base3 'active_run.txt') -Raw).Trim()
    $trialDb = Read-Host 'Paste exact Trial DB path printed by ingest_v3, without quotes'
    if (-not (Test-Path -LiteralPath $trialDb -PathType Leaf)) { throw 'Trial DB missing' }
    $copy3 = Join-Path $base3 "$run3.sqlite3"
    KPython -c "from db_phase4 import backup; import sys; backup(sys.argv[1],sys.argv[2]); print('BACKUP OK:',sys.argv[2])" "$trialDb" "$copy3"
}
```

Backup từ chối file đích có sẵn. Nếu nguồn đã được backup thì tái sử dụng bản đúng tên đã có hoặc chọn tên mới có chủ đích. Không xóa file cũ. Kiểm tra count/integrity trước khi dùng tiếp.

**Điều kiện PASS:** Unit test OK; dữ liệu thường đủ; duplicate/invalid/conflict/rollback đúng; restart và reconnect có log; nguồn giữ `simulation`; database chính `energy.db` không bị sửa.

<a id="phase-4"></a>
## 4. PHASE 4 — SQLITE SCHEMA, BACKUP VÀ KIỂM TRA GHI DỮ LIỆU

**Mục tiêu:** Audit cấu trúc, ràng buộc, index, backup và migration cộng thêm trên bản sao mới; kiểm tra tính nhất quán và đọc/ghi đồng thời. File `db_phase4.py`, `test_db_phase4.py`, `common.py`, `db/schema.sql`.

### 4.1. Ánh xạ schema đề cương với repo thực tế

| Tên chức năng trong đề cương | Bảng/view đang dùng |
|---|---|
| telemetry_1s | `clean_samples`; view `telemetry_raw` |
| Log nhận | `raw_samples`, `rx_log` |
| power_15m | `agg_15min` + `phase5_slot_quality` ở Phase 5 |
| forecast_24h | `forecasts`, `forecast_metrics` |
| Trạng thái/sự kiện | `events`, `link_stats`, `device_config` |
| Người dùng | `users` |

Khóa chính clean: `(device_id, boot, seq)`; agg: `(device_id, slot)`; forecast: `(device_id, made_at, slot, model)`. `rx_log.raw_id` tham chiếu raw và unique. SQLite WAL giúp reader và writer đồng thời, nhưng không thay backup. Tính năng `synchronous` phụ thuộc connection, không suy ra toàn bộ code cũ đã dùng FULL.

### 4.2. Unit test và audit chỉ đọc

```powershell
. {
    KPython -m unittest -v test_db_phase4
    KPython db_phase4.py audit
    KPython db_phase4.py audit --phase3-run normal900
}
```

Lệnh `audit` không chỉ định `--phase3-run` đọc `backend/energy.db`. Nếu không có bản backup `normal900.sqlite3` ở đường dẫn mục 3.4, thay `normal900` bằng run thực tế đã backup. Không tạo database rỗng để vượt audit. Kỳ vọng 4 test OK, integrity/foreign-key check OK, 10 query contracts OK, thống kê index/count. Dòng `RAW OLDER THAN 30D (dry run)` chỉ đếm, không xóa.

### 4.3. Tạo bản sao mới (chỉ cần khi muốn chạy lại)

```powershell
. {
    $stamp4 = Get-Date -Format yyyyMMdd_HHmmss
    $legacy4 = "legacy_review_$stamp4"
    $sim4 = "sim900_review_$stamp4"
    $run3 = 'normal900' # Ten backup da co, thay bang ten that neu khac
    KPython db_phase4.py prepare --run "$legacy4"
    KPython db_phase4.py prepare --phase3-run "$run3" --run "$sim4"
    KPython db_phase4.py audit-copy --run "$legacy4"
    KPython db_phase4.py audit-copy --run "$sim4"
}
```

Runner tạo `snapshot.sqlite3` và `working.sqlite3` dưới `D:\Study\KLTN\backups\phase4\<run>`. Migration chạy trên working, lặp lại hai lần và đối chiếu fingerprint theo các cột gốc. `WAL READER/WRITER, UNIQUE KEY AND ROLLBACK PROBE PASSED` là phép thử scratch riêng. Mốc đã đạt trên máy bạn: `legacy_review`, `sim900_review`; giữ nguyên và dùng lại nếu không cần tạo bản mới.

**Kết quả:** `RESULT: ORIGINAL ROWS AND QUERY CONTRACTS PRESERVED`, `RESULT: PHASE4 COPY TEST PASSED`, `RESULT: AUDIT PASSED (structural checks only)`. Legacy không có nguồn rõ được đánh dấu `unverified`; không tự gọi là đo thật. Với sim900 đã xác nhận: 900 clean, 902 raw, 902 RX được giữ.

**Điều kiện PASS:** 4 test OK, backup mới không ghi đè, input/contract giữ nguyên, WAL/rollback probe đạt. Không áp dụng migration hay retention vào database chính trong bài này.

<a id="phase-5"></a>
## 5. PHASE 5 — TỔNG HỢP CÔNG SUẤT 15 PHÚT

**Mục tiêu:** Tổng hợp đúng khoảng UTC; tính coverage bằng số giây hợp lệ không xung đột; tách công suất, điện năng danh định và điện năng ngoại suy. File `aggregate_v5.py`, `phase5.py`, `demo_phase5.py`, `test_aggregate_v5.py`, `test_phase5_workflow.py`.

### 5.1. Công thức và quy tắc

```text
slot = (ts // 900) * 900
Khoảng = [slot, slot + 900)
Chỉ xét khi now >= slot + 900 + 30
N = số giây có mẫu hợp lệ và không xung đột
coverage = N / 900
P_avg = sum(P_s) / N, nếu N > 0
```

Cùng giây, cùng công suất: chỉ đếm một giây. Cùng giây, công suất khác nhau: loại cả giây khỏi phép tổng hợp. Không dùng COUNT(*) thay số giây phủ. Đủ chuẩn khi N >= 720 (80%). Không làm tròn coverage trước khi xét chuẩn, không điền công suất 0 cho khoảng thiếu. `agg_15min` chỉ giữ khoảng accepted; bảng `phase5_slot_quality` giữ cả `accepted`, `insufficient`, `empty`.

| Trường | Ý nghĩa |
|---|---|
| `p_avg_observed_w` | Công suất trung bình quan sát, W |
| `energy_observed_nominal_kwh` | sum(P_s)/3.600.000, giả định mỗi mẫu đại diện 1 giây |
| `energy_estimated_kwh` | P_avg/4.000, ước tính cả khoảng 15 phút |
| `energy_full_nominal_kwh` | Chỉ có khi N=900; vẫn là tích phân danh định |

Ví dụ 1.000 W, 720 giây: coverage 80%, P_avg 1.000 W, điện năng danh định quan sát 0,200 kWh và ngoại suy 0,250 kWh. Hai đại lượng không bằng nhau khi thiếu mẫu. Khoảng rỗng có P_avg và ngoại suy NULL; tổng đóng góp danh định bằng 0 không chứng minh thiết bị tiêu thụ 0 kWh.

`phase5.py` tạo snapshot, tính trên working copy, không tự đồng bộ mẫu mới từ nguồn. UPSERT theo key, chạy lặp lại cùng đầu vào và mốc đánh giá không thêm bản ghi trùng. Bản ghi đến muộn có thể làm thay đổi chất lượng và trạng thái khi tính lại.

### 5.2. Unit test và demo có đáp án

```powershell
. {
    KPython -m unittest -v test_aggregate_v5 test_phase5_workflow
    $phase5Demo = "D:\Study\KLTN\backups\phase5\demo_$(Get-Date -Format yyyyMMdd_HHmmss_fff)"
    KPython demo_phase5.py --workspace "$phase5Demo"
}
```

Mong đợi 22 test OK. Demo cố định ngày 11/12/2026, 00:00–02:00 UTC (07:00–09:00 Việt Nam):

| Giờ VN | Giây hợp lệ | Coverage (%) | Trạng thái | P_avg accepted (W) |
|---|---:|---:|---|---:|
| 07:00 | 900 | 100 | accepted | 1.000 |
| 07:15 | 720 | 80 | accepted | 1.000 |
| 07:30 | 719 | 79,8889 | insufficient | — |
| 07:45 | 0 | 0 | empty | — |
| 08:00 | 900 | 100 | accepted | 200 |
| 08:15 | 899 | 99,8889 | accepted | 200 |
| 08:30 | 718 | 79,7778 | insufficient | — |
| 08:45 | 900 | 100 | accepted | 0 |

```text
SYNTHETIC INPUT ROWS: 5764
EXPECTED CLOSED SLOTS: 8; ACCEPTED: 5; INSUFFICIENT: 2; EMPTY: 1
OPEN SLOT EXCLUDED: yes
SECOND RUN CHANGED ROWS: 0
RESULT: PHASE5 DEMO PASSED
```

Working DB của demo ở `$phase5Demo\review\working.sqlite3`. Đây là fixture kiểm thử thuật toán, không phải 5.764 mẫu đã thu từ MQTT/PCB.

### 5.3. Dùng dữ liệu normal900 đã kiểm tra

```powershell
. {
    $phase5Source = 'D:\Study\KLTN\backups\phase4\sim900_review\working.sqlite3'
    if (-not (Test-Path -LiteralPath $phase5Source -PathType Leaf)) { throw 'Select actual Phase 4 working DB' }
    $phase5Work = "D:\Study\KLTN\backups\phase5\normal900_$(Get-Date -Format yyyyMMdd_HHmmss_fff)"
    KPython phase5.py prepare --source "$phase5Source" --workspace "$phase5Work"
    KPython phase5.py run --workspace "$phase5Work"
    KPython phase5.py report --workspace "$phase5Work"
    KPython phase5.py verify --workspace "$phase5Work"
    KPython phase5.py run --workspace "$phase5Work"
}
```

Ở lượt đã chạy trước đây, 900 mẫu chia thành hai khoảng (556 và 344 giây) nên không khoảng nào đạt 720. Kết quả 0 accepted là đúng, không phải mất 900 mẫu. Không dịch timestamp hoặc nhân bản mẫu để ép đủ coverage. Lượt khác có thể phân bổ khác. Input không đổi và các khoảng đã đóng từ lâu → lần run sau `changed_rows: 0`.

Đường dẫn đã báo PASS trên máy bạn:

- `D:\Study\KLTN\backups\phase5\demo_20261212_020656\review\working.sqlite3`
- `D:\Study\KLTN\backups\phase5\normal900_20261212_020730\working.sqlite3`

Có thể dùng lại hai file trên ở Phase 6, không cần tạo lại demo. Để tính lại demo mới theo dải rõ ràng (chỉ khi có mục đích kiểm thử), chạy:

```powershell
KPython phase5.py run --workspace "$phase5Demo\review" --start '2026-12-11T00:00:00Z' --end '2026-12-11T02:00:00Z' --as-of '2026-12-11T02:00:35Z'
```

**Điều kiện PASS:** 22 test; demo khớp 8/5/2/1 và không đổi khi chạy lại; verify bảo toàn raw/RX/clean và integrity; ghi rõ nguồn; thiếu không thành 0. Không áp dụng scheduler cũ vào workspace này.

<a id="phase-6"></a>
## 6. PHASE 6 — KẾT NỐI SQLITE VỚI GRAFANA

**Mục tiêu:** Kiểm tra truy vấn SQL, thời gian, coverage, biểu đồ lịch sử và cập nhật realtime khi SQLite đang được ghi. File `phase6_grafana.py`, `test_phase6_grafana.py`, `phase6_demo.json`, `phase6_normal900.json`, `phase6_live.json`.

### 6.1. Kiểm tra SQL lịch sử trước

```powershell
. {
    KPython -m unittest -v test_phase6_grafana
    $demo6 = 'D:\Study\KLTN\backups\phase5\demo_20261212_020656\review\working.sqlite3'
    $normal6 = 'D:\Study\KLTN\backups\phase5\normal900_20261212_020730\working.sqlite3'
    KPython phase6_grafana.py check --profile demo --db "$demo6"
    KPython phase6_grafana.py check --profile normal900 --db "$normal6"
}
```

Nếu đã tạo workspace Phase 5 mới, chọn đường dẫn mới thật tương ứng. Kỳ vọng 5 test OK và 18 câu SQL mỗi profile; demo 8/5/2/1, normal900 2/0/2/0 đối với bộ dữ liệu đã báo. Không coi SQL Python chạy đúng là đã PASS giao diện Grafana.

### 6.2. Kiểm tra dịch vụ Grafana và plugin SQLite

```powershell
. {
    Get-Service -Name '*grafana*' -ErrorAction SilentlyContinue
    Get-Process -Name grafana,grafana-server -ErrorAction SilentlyContinue
    Test-NetConnection 127.0.0.1 -Port 3000
    Invoke-RestMethod 'http://127.0.0.1:3000/api/health' | ConvertTo-Json
}
```

Nếu health trả database ok, ghi lại version và mở http://127.0.0.1:3000. Nếu chưa chạy, xác định service/binary thực tế và khởi động riêng Grafana, không dùng `start_all.ps1`. Ví dụ khi cài Grafana tại đường dẫn chuẩn, chưa có instance khác chạy cùng data directory/cổng:

```powershell
. {
    $GrafanaHome = 'C:\Program Files\GrafanaLabs\grafana'
    Test-Path "$GrafanaHome\bin\grafana.exe"
    & "$GrafanaHome\bin\grafana.exe" --version
    & "$GrafanaHome\bin\grafana.exe" cli --homepath "$GrafanaHome" plugins ls
    $env:GF_SERVER_HTTP_ADDR = '127.0.0.1'
    $env:GF_AUTH_ANONYMOUS_ENABLED = 'false'
    $env:GF_SECURITY_ALLOW_EMBEDDING = 'false'
    & "$GrafanaHome\bin\grafana.exe" server --homepath "$GrafanaHome"
}
```

Nếu binary/CLI khác, kiểm tra phiên bản/help thực tế. Dùng service đã cài nếu phù hợp. Plugin cần `frser-sqlite-datasource`; repo cũ ghi 4.0.6, không bắt buộc hạ bản đang chạy. Nếu thiếu, chọn bản tương thích từ [catalog chính thức](https://grafana.com/grafana/plugins/frser-sqlite-datasource/) và restart riêng Grafana. Không bật anonymous hoặc cho phép attach DB tùy ý để xử lý lỗi.

### 6.3. Tạo datasource và import dashboard lịch sử

Grafana → Connections → Data sources → Add new data source → SQLite. Tạo hai datasource mới, không đổi datasource mặc định của hệ thống cũ:

| Datasource | File Path |
|---|---|
| `KLTN_Phase6_Demo` | `D:/Study/KLTN/backups/phase5/demo_20261212_020656/review/working.sqlite3` |
| `KLTN_Phase6_Normal900` | `D:/Study/KLTN/backups/phase5/normal900_20261212_020730/working.sqlite3` |

Path Options: `mode=ro&_busy_timeout=5000` (nếu plugin có mục tương ứng); Attach Limit: 0; Save & test. Dùng file path trên máy chạy Grafana, không phải trên máy chỉ mở trình duyệt. Không dùng `immutable=1` cho database đang được ghi.

Dashboards → New → Import → Upload JSON → chọn file tương ứng trong backend → ánh xạ datasource → Import, giữ UID riêng.

| Dashboard | Time picker (giờ VN) | Kết quả mong đợi |
|---|---|---|
| phase6_demo.json | 11/12/2026 07:00–09:00 | 8 khoảng, 5 accepted; công suất hợp lệ 1.000, 1.000, 200, 200, 0 W; 2 thiếu, 1 rỗng |
| phase6_normal900.json | 11/12/2026 23:15–23:45 | 2 khoảng thiếu, coverage 61,7778% và 38,2222%; đồ thị raw có dữ liệu |

Hai database này chưa có dự báo nên panel forecast No data là đúng. Time zone `Asia/Ho_Chi_Minh`; timestamp dạng số từ SQLite trả epoch giây. `$__from/$__to` của Grafana là mili giây và phải chia 1000 khi so với ts/slot. Query type Time series, Time formatted columns `time` cho biểu đồ. Không nối qua dữ liệu thiếu hoặc nhân ts với 1000.

### 6.4. Kiểm tra live trong Phase 6 (nếu cần nghiệm thu riêng)

Terminal 1 (sau B.1):

```powershell
. {
    $run6 = "grafana_live_$(Get-Date -Format yyyyMMdd_HHmmss)"
    KPython ingest_v3.py --run "$run6"
}
```

Đợi READY, lấy chính xác `Trial DB:`. Tạo datasource mới `KLTN_Phase6_Live120`, path là file đó, mode=ro, attach limit 0. Import `phase6_live.json`, chọn đúng datasource. Time range Last 5 minutes, refresh 5s. Sau khi UI sẵn sàng, Terminal 2:

```powershell
KPython simulator_v2.py --count 120 --seed 42
```

Quan sát ít nhất hai lần refresh có timestamp/số mẫu khác nhau. Sau khi phát xong, dừng subscriber có kiểm soát và kiểm tra:

```powershell
. {
    $liveDb = Read-Host 'Paste full Trial DB path without quotes'
    KPython phase6_grafana.py check --profile live --db "$liveDb" --expected 120
}
```

Mong đợi 120 clean, một boot seq 0..119, 12 SQL queries OK. Nếu không đủ mẫu, ghi lại log và điều tra. Sau 5 phút không có mẫu mới, Last 5 minutes có thể trống; dùng mốc tuyệt đối của lần chạy để xem lại. Live V3 chưa có scheduler tổng hợp, đừng chờ dự báo trong dashboard này.

**Điều kiện PASS:** 5 test, 2 bộ SQL lịch sử, Save & test datasource thật; Inspect Data khớp expected; live ít nhất hai lần refresh khác nhau, 120 mẫu và SQL check đạt. Nếu đã chuyển sang Phase 8, có thể lấy bằng chứng tương đương từ bài kiểm thử live tích hợp, nhưng ghi rõ đó là dashboard/workspace Phase 8, không tự đánh dấu toàn bộ các profile Phase 6 đã đạt. Hiện Phase 6 vẫn chưa chốt UI trong log được cung cấp.

<a id="phase-7"></a>
## 7. PHASE 7 — MACHINE LEARNING DỰ BÁO 24 GIỜ

**Mục tiêu:** Xây dựng baseline và hai mô hình, so sánh bằng cùng target test; lưu artifact để tái lập. File `forecast_v7.py`, `verify_phase7.py`, `test_forecast_v7.py`.

### 7.1. Phương pháp

- Chuỗi 15 phút đều đặn: 96 bước/ngày, 672 bước/tuần. Tối thiểu 42 ngày = 4.032 slot; tối đa 35.040 slot/lần. Mỗi tập train/validation/test phải có >=80% slot quan sát được (khác với ngưỡng 720 giây trong từng khoảng V5).
- Chia theo thời gian 70/15/15; không random shuffle, không xóa NaN làm lệch trục. Dữ liệu V5 chỉ dùng khoảng accepted và kiểm tra nguồn/khớp hai bảng.
- Seasonal Naive: giá trị cùng thời điểm ngày trước, dự phòng tuần trước rồi giá trị cuối biết được; ghi fallback, không biến actual thiếu thành số đo.
- ARIMA dùng SARIMAX với order (1,0,0) hoặc (2,0,0), constant và Fourier ngày/tuần; xử lý thiếu trong state-space, chọn order theo MAE validation.
- XGBoost direct multi-horizon: một model dự báo theo h=1..96, các lag/rolling/calendar chỉ lấy prefix trước origin; chọn max_depth 3 hoặc 5 bằng MAE validation. Refit train+validation rồi đánh giá test rolling-origin; không dùng actual trong cửa sổ đang dự báo.
- Đánh giá trên cùng target có actual; không công bố superiority nếu không thắng baseline. Clip dự báo âm về 0 theo miền bài toán; không sửa actual. Sau test mới fit mô hình cuối trên toàn bộ lịch sử để tạo dự báo cuối.

| Chỉ số | Công thức | Đơn vị |
|---|---|---|
| MAE | mean(abs(y - y_hat)) | W |
| RMSE | sqrt(mean((y - y_hat)^2)) | W |
| WAPE | 100 × sum(abs(y-y_hat))/sum(abs(y)); NULL nếu mẫu số 0 | % |
| sMAPE | mean(200 × abs(y-y_hat)/(abs(y)+abs(y_hat))); cặp 0/0 đóng góp 0 | % |

### 7.2. Chạy kiểm thử và thí nghiệm demo

```powershell
. {
    KPython -c "import sys,sqlite3,numpy,scipy,statsmodels,xgboost; print(sys.version); print('SQLite',sqlite3.sqlite_version); print('NumPy',numpy.__version__); print('SciPy',scipy.__version__); print('statsmodels',statsmodels.__version__); print('XGBoost',xgboost.__version__)"
    KPython -m pip check
    KPython -W error::ResourceWarning -m unittest -v test_forecast_v7
    $phase7Work = "D:\Study\KLTN\backups\phase7\demo_$(Get-Date -Format yyyyMMdd_HHmmss_fff)"
    KPython forecast_v7.py demo --workspace "$phase7Work"
    KPython verify_phase7.py --workspace "$phase7Work"
    Get-Content -LiteralPath (Join-Path $phase7Work 'test_metrics.json')
    Get-Content -LiteralPath (Join-Path $phase7Work 'manifest.json')
}
```

Bản `test_forecast_v7.py` hiện trên GitHub đã dùng `closing(sqlite3.connect(p)) as c, c:` để đóng connection trước khi Windows xóa file tạm. Lỗi WinError 32 từng gặp không cần cài lại SQLite.

Demo tự tạo chuỗi aggregate fixture, không cần broker/simulator/Grafana, không mất 42 ngày chờ. Từ 01/09/2026 00:00 đến 13/10/2026 00:00 VN (end exclusive), 4.032 slot, 4.024 có giá trị và 8 thiếu; nhãn `synthetic_aggregate_fixture`. Không có coverage 1 Hz thực tế.

```text
Ran 9 tests ... OK
SPLIT: train=2822; validation=605; test=605
VALIDATION ORIGINS: 6; TEST ORIGINS: 6
FORECAST ROWS: 288 (96 per model)
RESULT: PHASE7 EXPERIMENT PASSED
INPUT HASH AND SPLITS: OK
TEST TARGETS AND METRICS: OK
MODEL RELOAD: 96/96 per model
SQLITE OUTPUT: 288 forecasts, 3 metric rows; integrity OK
RESULT: PHASE7 VERIFY PASSED
```

6 origin × 96 target = 576 mỗi tập validation/test; 29 slot đuôi chưa đủ một cửa sổ. Validation có 573 actual, test có 574 actual. `manifest.json` status complete chỉ ghi ở cuối lần chạy thành công.

### 7.3. Kết quả thực tế đã nghiệm thu trên Windows

Workspace: `D:\Study\KLTN\backups\phase7\demo_20261212_121706_400`.

| Mô hình | n | MAE (W) | RMSE (W) | WAPE (%) | sMAPE (%) |
|---|---:|---:|---:|---:|---:|
| Seasonal Naive | 574 | 32,6528 | 42,1909 | 10,5429 | 13,1297 |
| ARIMA | 574 | 87,4329 | 103,1287 | 28,2304 | 36,6927 |
| XGBoost | 574 | 26,9317 | 34,7292 | 8,6957 | 10,4653 |

ARIMA chọn order (2,0,0), XGBoost chọn max_depth=3 theo MAE validation. XGBoost thấp nhất cả 4 metric trên fixture; giảm MAE khoảng 17,52% so với Naive. ARIMA kém baseline, vẫn giữ kết quả. Các metric có thể khác với bản Linux do phiên bản thư viện; không ép giống số tham khảo. **Không tuyên bố đây là độ chính xác dự báo điện gia đình thật.**

Các file cần giữ: `input_series.csv`, `validation.json`, `test_predictions.csv`, `test_metrics.json`, `arima_evaluation.json`, `arima_final.json`, `xgboost_evaluation.json`, `xgboost_final.json`, `forecast_24h.csv`, `forecast_review.sqlite3`, `manifest.json`. Manifest lưu nguồn, device, split, config, seed, phiên bản và SHA-256 đầu vào/mã. Test metric đánh giá cửa sổ lịch sử, không phải 96 forecast cuối chưa có actual. Backtest snapshot chưa tái dựng availability của từng mẫu đến muộn tại origin.

### 7.4. Chạy trên dữ liệu V5 đủ sáu tuần (khi đã có)

Không dùng DB normal900 hay demo Phase 5 để huấn luyện 42 ngày. Không dùng đường dẫn mẫu `YOUR_V5_WORKSPACE` như file thật. Khi đã có database đủ điều kiện, dùng đường dẫn và mốc thực tế; ví dụ dưới hỏi trực tiếp để không đưa sai tên file:

```powershell
. {
    $sourceDb = Read-Host 'Full path to the qualified V5 database'
    if (-not (Test-Path -LiteralPath $sourceDb -PathType Leaf)) { throw 'Source DB not found' }
    $device = Read-Host 'Device ID matching V5 source'
    $sourceLabel = Read-Host 'Existing source label: simulation or unverified or real'
    $start = Read-Host 'Start ISO datetime with offset, aligned 15 min'
    $end = Read-Host 'Exclusive end ISO datetime with offset, aligned 15 min'
    $run7 = "D:\Study\KLTN\backups\phase7\v5_$(Get-Date -Format yyyyMMdd_HHmmss_fff)"
    KPython forecast_v7.py run --db "$sourceDb" --device-id "$device" --source "$sourceLabel" --start "$start" --end "$end" --workspace "$run7"
    KPython verify_phase7.py --workspace "$run7"
}
```

Chọn dải thời gian trước khi xem test, đã đóng +30 giây, đủ thời lượng và nguồn nhất quán. `real` chỉ có nghĩa nhãn đó đã tồn tại; không tự gán bằng CLI. Nếu bước run thất bại thì không chạy verify (hàm KPython chặn khối lệnh khi lỗi). Thu liên tục 42 ngày ở 1 Hz tương ứng 3.628.800 giây/một thiết bị theo kế hoạch; phải có chiến lược lưu trữ/backup, giám sát chất lượng. Không giả raw để đạt số này.

### 7.5. Xem dự báo trên Grafana ngay

Cách khuyến nghị: import artifact vào workspace `review` của Phase 8 (mục 8.7). Nếu chỉ xem DB Phase 7, tạo datasource read-only riêng trỏ `forecast_review.sqlite3`, không dùng dashboard raw/quality vì file không có schema đầy đủ. Query ví dụ:

```sql
SELECT slot AS time, p_hat AS xgboost_w
FROM forecasts
WHERE device_id = 'esp32_sim_phase7_fixture' AND model = 'xgboost'
  AND slot >= $__from / 1000.0 AND slot < $__to / 1000.0
ORDER BY slot;
```

Thêm hai query riêng cho naive và arima. Chọn **13/10/2026 00:00 đến 14/10/2026 00:00**, múi giờ Việt Nam. Không chọn Last 24 hours tháng 12 vì dự báo demo thuộc tháng 10. Bảng metric: `SELECT model,mae,rmse,wape,smape,n FROM forecast_metrics ORDER BY model;`.

**Điều kiện PASS:** 9 test OK, experiment/verify pass, 96 bước mỗi model, metrics cùng tập target, manifest complete và giữ đúng provenance. Phase 7 của bạn đã đạt điều kiện này trong phạm vi demo; không cần fit lại để tiếp tục Phase 8.

---

<a id="phase-8"></a>
## 8. PHASE 8 — TÍCH HỢP HỆ THỐNG VÀ KIỂM THỬ ESP32

**Mục tiêu:** Đồng bộ receiver, scheduler, ML, API, App và Grafana cùng workspace; kiểm thử trước bằng simulator, sau đó mới nhận ESP32 thật. Chế độ giám sát không điều khiển tải điện.

### 8.1. File và unit test

| File | Vai trò |
|---|---|
| `phase8.py` | init/serve/simulate/report/verify/check-api/grafana/backup/create-user/doctor |
| `phase8_common.py` | Kiểm tra identity, kết nối đúng DB, foreign keys, đóng connection, process lock |
| `pipeline_v8.py`, `ingest_v8.py` | MQTT exact topic, validation V3, ghi atomic, manual ACK, reconnect, log |
| `scheduler_v8.py` | Tổng hợp V5, dirty slots, grace, kiểm tra dự báo định kỳ |
| `forecast_v8.py` | Dự báo V7 từ snapshot và publish; import review đã verify |
| `api_v8.py` | REST/WebSocket/JWT workspace, đọc đúng device/source, chặn commands |
| `grafana_v8.py` | Sinh JSON 15 panel/query theo đúng workspace |

```powershell
. {
    & $py -c "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('httpx') else 1)"
    if ($LASTEXITCODE -ne 0) { KPython -m pip install httpx }
    KPython -m pip check
    KPython phase8.py doctor
    KPython -W error::ResourceWarning -m unittest -v test_pipeline_v8 test_forecast_v8 test_api_v8 test_phase8_workflow
}
```

Kỳ vọng 56 test OK theo bộ phát hành đã kiểm thử Linux. Không cài AMQTT trên Windows: broker này chỉ dùng trong kiểm thử phát triển trước đó. Dùng Mosquitto hiện tại. Cần lưu kết quả Windows, không mặc định PASS chỉ vì trên GitHub có file test.

### 8.2. Tạo workspace simulation lần đầu

Nếu `active_simulation.txt` đã trỏ đến workspace hiện tại và đã tạo tài khoản, bỏ qua khối init này; dùng Quick Start C.1. Chỉ tạo mới khi chủ động cần test sạch/khác cấu hình. Không xóa workspace trước.

Terminal 1 (B.1):

```powershell
. {
    $root8 = 'D:\Study\KLTN\backups\phase8'
    $phase8Work = Join-Path $root8 "live_$(Get-Date -Format yyyyMMdd_HHmmss_fff)"
    KPython phase8.py init --workspace "$phase8Work" --mode simulation --device-id esp32_sim_01 --mqtt-host 127.0.0.1 --mqtt-port 1883 --mqtt-user backend
    KPython phase8.py create-user --workspace "$phase8Work" --username phase8_viewer
    KPython phase8.py doctor --workspace "$phase8Work" --check-mqtt
    Set-Content -LiteralPath (Join-Path $root8 'active_simulation.txt') -Value $phase8Work -Encoding utf8
    KPython phase8.py serve --workspace "$phase8Work" --host 127.0.0.1 --port 8008
}
```

Tạo mật khẩu API 8–72 byte UTF-8 (bcrypt limit), nhập lại khi được yêu cầu. Tài khoản API và MQTT độc lập. Không công khai password/JWT/`api_secret.txt`. `create-user` là tạo mới, không gọi lại với username đã tồn tại trong cùng DB. `serve` hỏi mật khẩu MQTT của broker. Chờ READY và API khởi động; script quản lý child process, nếu một thành phần thoát bất ngờ thì dừng nhóm. Không chạy hai stack cùng workspace.

Mặc định scheduler quét khoảng 5 giây, đóng khoảng sau grace 30 giây; forecast worker kiểm tra khi khởi động và mỗi 3.600 giây. `--forecast-every 0` tắt lịch dự báo tự động nếu chủ động muốn chạy thủ công. Không cần tạo user hoặc dashboard lại khi chỉ restart.

### 8.3. Smoke test MQTT và HTTP

Terminal 2 (B.1), sau khi receiver READY:

```powershell
. {
    $phase8Work = (Get-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_simulation.txt' -Raw).Trim()
    KPython phase8.py report --workspace "$phase8Work"
    $health = Invoke-RestMethod 'http://127.0.0.1:8008/health'
    $health | ConvertTo-Json
    KPython phase8.py simulate --workspace "$phase8Work" --count 60 --seed 42
    KPython phase8.py report --workspace "$phase8Work"
    KPython phase8.py check-api --workspace "$phase8Work" --url http://127.0.0.1:8008 --username phase8_viewer
    KPython phase8.py grafana --workspace "$phase8Work"
}
```

Nếu workspace **mới và trước đó chưa có mẫu**, kiểm tra thêm:

```powershell
KPython phase8.py verify --workspace "$phase8Work" --expected-samples 60
```

Nếu dùng workspace đã chạy, đối chiếu chênh lệch `rows.clean_samples` trước/sau thay vì áp số 60 cố định. Đợi receiver xử lý hết bản tin cuối nếu publisher đã kết thúc nhưng count chưa kịp cập nhật. Không phát thêm để che mẫu thiếu. Kỳ vọng tăng 60 clean, nguồn simulation, 0 invalid/conflict trong lượt thường; raw/RX có thể nhiều hơn do presence; HTTP đúng workspace_id; 15 query SQL OK. API `/health` chỉ chứng minh liveness/database và identity, không chứng minh MQTT READY.

Báo cáo cần giữ `database`, `run_id`, `rows`, `outcomes`, `latest`, `age_seconds`, `slot_quality`, `pending_dirty_slots`, `runtime`, `forecast_status`, `integrity`. Sau 60 mẫu, accepted có thể 0; `waiting_for_data` là đúng.

### 8.4. Tạo dashboard Phase 8 chính xác (làm một lần cho workspace)

```powershell
. {
    $phase8Work = (Get-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_simulation.txt' -Raw).Trim()
    KPython phase8.py grafana --workspace "$phase8Work"
    $dash8 = Join-Path $phase8Work 'phase8_dashboard.json'
    $database8 = Join-Path $phase8Work 'working.sqlite3'
    Get-Item -LiteralPath $dash8, $database8
    $d = Get-Content -LiteralPath $dash8 -Raw | ConvertFrom-Json
    Write-Host "UID: $($d.uid)"
    Write-Host "DB: $database8"
    explorer.exe "$phase8Work"
}
```

`phase8.py init` cũng sinh dashboard; lệnh `grafana` tái sinh và kiểm tra SQL. Việc tái sinh file JSON trên disk **không tự cập nhật dashboard đã import trong Grafana**. Nếu đã sửa dashboard trong Grafana, lưu/export bản tùy chỉnh trước khi import lại để tránh mất cấu hình. Không import hai file manifest/inspected sources.

1. Mở http://127.0.0.1:3000, Connections → Data sources → Add new data source → SQLite.
2. Name `KLTN_Phase8_Live` (nếu nhiều workspace dùng tên riêng để tránh nhầm). Path = chính xác `$database8`, có thể đổi dấu `\` thành `/` khi nhập Windows path. Không nhập dấu `...` hoặc chỉ tên thư mục. Path Options `mode=ro&_busy_timeout=5000`; Attach Limit 0; Save & test.
3. Dashboards → New → Import → Upload `$dash8`; chọn đúng datasource tại ô `DS_PHASE8_SQLITE`. Không đổi datasource mặc định cũ. Giữ UID `p8-...` của lần init. Nếu UI plugin yêu cầu chọn lại query, dùng SQL và timeColumns được mô tả trong mục 8.5.
4. Mở dashboard tên `KLTN Phase 8 — simulation — esp32_sim_01`. Panel “Workspace / nguồn dữ liệu” phải có `run_id` giống `/health.workspace_id`. Tên dashboard giống nhau không đủ chứng minh đúng workspace.
5. Khi xem live, chọn Last 5 minutes và refresh 5s. Dashboard generator mặc định `now-30m` đến `now+24h` để xem cả tương lai; với khoảng dài, dữ liệu raw được gộp trung bình tối đa 1.800 điểm. Đây là gộp hiển thị, không thay thuật toán V5. Panel bảng mẫu cuối đọc trực tiếp và có `age_seconds`.

Mở nhanh dashboard đã import (không dùng nút Grafana cũ trong App):

```powershell
Start-Process "http://127.0.0.1:3000/d/$($d.uid)?from=now-5m&to=now&refresh=5s"
```

### 8.5. Kiểm tra App và Grafana đồng thời — trường hợp Grafana đứng yên

Mở App theo C.2 và dashboard theo 8.4. Trong App chọn server `http://127.0.0.1:8008`, đăng xuất/đăng nhập lại `phase8_viewer`, bật giám sát. Mở simulator theo C.4 (120 mẫu hoặc liên tục). Trong khi đang phát, kiểm tra lần lượt:

**(a) Backend:** mở terminal mới chạy B.1 và `phase8.py report`, xác nhận `rows.clean_samples` tăng, `latest.ts` mới, `latest.age_seconds` nhỏ. `/health.workspace_id` đúng. Nếu không có mẫu mới thì kiểm tra log receiver, MQTT topics/ACL, mật khẩu, publisher và validator trước.

**(b) Grafana Explore:** chọn đúng datasource Phase 8 và format Table. Chạy lại hai truy vấn dưới ít nhất hai lần, cách nhau khoảng 5–10 giây khi simulator đang phát:

```sql
SELECT key, value
FROM phase8_meta
WHERE key IN ('run_id', 'mode', 'source', 'device_id')
ORDER BY key;
```

```sql
SELECT COUNT(*) AS total_samples,
       datetime(MAX(ts), 'unixepoch', '+7 hours') AS latest_vn,
       unixepoch() - MAX(ts) AS age_seconds
FROM clean_samples
WHERE device_id = 'esp32_sim_01' AND source = 'simulation' AND flag = 0;
```

Mẫu đếm/timestamp phải tăng nếu có dữ liệu mới, `run_id` khớp terminal. `no such table: phase8_meta` cho thấy datasource không phải workspace Phase 8 hợp lệ hoặc schema sai. `age_seconds` lớn chứng tỏ mẫu cũ; không coi chỉ có giá trị khác NULL là realtime.

**(c) Nếu Explore tăng nhưng biểu đồ không tăng:** panel Công suất tác dụng → Edit, xác nhận datasource đang chọn, Time series, time formatted columns `time`, thời gian Last 5 minutes, refresh 5s. Thử query sau trên panel thử nghiệm hoặc lưu bản riêng (không thay mã generator):

```sql
SELECT ts AS time, p AS power_w
FROM clean_samples
WHERE device_id = 'esp32_sim_01' AND source = 'simulation' AND flag = 0
  AND ts >= $__from / 1000.0 AND ts < $__to / 1000.0
ORDER BY ts ASC;
```

Dùng epoch giây; không nhân `ts * 1000`. Mở Inspect → Query/Data để kiểm tra lỗi nội suy `$__from/$__to`, trường time, số hàng và điểm mới nhất. Nếu cần hiển thị đường thay vì điểm, đổi Draw style/Line width ở panel thử. Không dùng query raw không giới hạn thời gian cho toàn bộ lịch sử nhiều tuần.

**(d) Nếu terminal tăng nhưng Explore không tăng:** đối chiếu datasource file Path và metadata; kiểm tra tài khoản service Grafana đọc được database/WAL/SHM, path options không immutable, cache nếu có. Không xóa sidecar hoặc đổi datasource thành writable. Nếu Grafana chạy máy khác, file D: phải thực sự truy cập được từ tiến trình Grafana; WAL được thiết kế cho cùng máy/ổ cục bộ, không lấy bản copy tĩnh làm datasource live.

**(e) Nếu App không cập nhật:** xác nhận server 8008, token đúng, bật monitor, URL Expo origin hợp lệ. Kiểm tra Network `/ws/live` và `check-api`; `/health` không cần token, `/latest` cần đăng nhập. Trên Windows chạy `Test-NetConnection 127.0.0.1 -Port 8008`. API Phase 8 cho origin localhost/127.0.0.1:8081 mặc định, nếu Expo chọn origin khác thì dùng cấu hình origin được phép phù hợp (xem 8.9). Tab Grafana bên trong App hiện mở UID cũ; mở dashboard trực tiếp bằng UID vừa lấy ở bước 8.4.

**(f) Tiêu chí live:** ít nhất hai lần refresh khác nhau, capture timestamp mới ở cùng thiết bị, App có số liệu thật từ simulator, report khớp workspace; bảng aggregate có thể chưa đạt và forecast trống khi mới chạy. Ghi nhận chênh lệch refresh giữa App và Grafana, không gọi đó là độ trễ end-to-end đã nghiệm thu.

### 8.6. Chạy đủ một khoảng 15 phút và backup

Giữ stack chạy. Sau smoke test 60, phát thêm 1.860 mẫu (khoảng 31 phút) để có cơ hội ít nhất một khoảng 15 phút trọn vẹn đã đóng +30 giây. Giữ App/Grafana mở để kiểm tra. Nếu đã phát thêm 120 hoặc chạy liên tục, lưu số trước/sau; không dùng 1.920 làm expected mặc định.

```powershell
. {
    $phase8Work = (Get-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_simulation.txt' -Raw).Trim()
    KPython phase8.py report --workspace "$phase8Work"
    KPython phase8.py simulate --workspace "$phase8Work" --count 1860 --seed 43
    KPython phase8.py verify --workspace "$phase8Work" --min-accepted-slots 1
    KPython phase8.py report --workspace "$phase8Work"
    KPython phase8.py backup --workspace "$phase8Work"
}
```

Riêng workspace sạch chỉ có 60 + 1.860 mẫu, có thể dùng `verify --expected-samples 1920 --min-accepted-slots 1`. Đợi scheduler xử lý các dirty slot đã đủ grace; nếu fail, đọc report, coverage và log thay vì cố đổi timestamp. Nếu không đủ mẫu, ghi số thực. Backup dùng SQLite API, không chép riêng file đang ghi. Dừng và mở lại `serve` với workspace cũ để thử restart; count không được giảm và không tạo trùng key cũ. Thử lỗi/reconnect trên workspace thử nghiệm riêng, không trộn vào phép đếm bình thường.

### 8.7. Xem lại 3 mô hình Phase 7 trên API/Grafana (không chờ 42 ngày)

Workspace review riêng, dùng cổng 8009. Không nạp dữ liệu review vào simulation/hardware. Chỉ cần chạy lần đầu để import kết quả đã nghiệm thu, không huấn luyện lại.

```powershell
. {
    $phase7Result = 'D:\Study\KLTN\backups\phase7\demo_20261212_121706_400'
    if (-not (Test-Path -LiteralPath (Join-Path $phase7Result 'manifest.json') -PathType Leaf)) { throw 'Accepted Phase 7 manifest not found' }
    $phase8Review = "D:\Study\KLTN\backups\phase8\review_$(Get-Date -Format yyyyMMdd_HHmmss_fff)"
    KPython phase8.py init --workspace "$phase8Review" --mode review
    KPython forecast_v8.py import-review --workspace "$phase8Review" --phase7-workspace "$phase7Result"
    KPython phase8.py create-user --workspace "$phase8Review" --username phase8_viewer
    KPython phase8.py grafana --workspace "$phase8Review"
    KPython phase8.py report --workspace "$phase8Review"
    Set-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_review.txt' -Value $phase8Review -Encoding utf8
    KPython phase8.py serve --workspace "$phase8Review" --host 127.0.0.1 --port 8009
}
```

Kỳ vọng 288 forecasts, 3 metric rows, source `synthetic_aggregate_fixture`; clean/agg/quality = 0. Tạo datasource `KLTN_Phase8_Review` trỏ `review...\working.sqlite3`, import `phase8_dashboard.json` sinh **sau import artifact**, chọn thời gian 13–14/10/2026 VN. Ba đường naive/arima/xgboost có 96 bước riêng. Không dùng Last 24 hours tháng 12. App có thể kết nối 8009, đăng nhập đúng account review, bật giám sát, xem tab Dự báo và Metrics; App cũ chỉ vẽ XGBoost/Naive chính, API/Grafana có thêm ARIMA. App có thể gọi nhầm dự báo lịch sử là “24 giờ tới”; khi trình bày hãy ghi rõ profile review, ngày đích và nguồn, không tuyên bố live.

Khởi động lại review đã tạo:

```powershell
. {
    $phase8Review = (Get-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_review.txt' -Raw).Trim()
    KPython phase8.py serve --workspace "$phase8Review" --host 127.0.0.1 --port 8009
}
```

Không gọi simulator cho review; không đòi telemetry tại đó. Sau khi xem, chuyển App lại 8008 và đăng nhập đúng workspace simulation.

### 8.8. Dự báo từ luồng đang thu thập

Chỉ có dự báo vận hành khi 4.032 mốc lịch sử V5 gần nhất đáp ứng điều kiện về nguồn, coverage từng tập, đóng khoảng, không còn dirty slot liên quan và dữ liệu gần nhất đủ mới (không quá một giờ tại lúc bắt đầu fit theo runner). `forecast_v8.py` chụp snapshot, chạy V7, verify, đối chiếu lại chữ ký đầu vào/origin và publish atomic kết quả. Nếu dữ liệu thay đổi hoặc biên thời gian đã sang origin mới, không công bố âm thầm; xem trạng thái `superseded`. Chạy lại cùng dữ liệu/origin không nhân đôi forecast.

```powershell
. {
    $phase8Work = (Get-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_simulation.txt' -Raw).Trim()
    KPython forecast_v8.py live --workspace "$phase8Work"
    KPython phase8.py report --workspace "$phase8Work"
}
```

Không chạy một forecast worker thủ công đồng thời với worker đang fit cùng workspace; có thể chọn `serve --forecast-every 0` nếu muốn chủ động chạy forecast. Khi còn ít dữ liệu, `waiting_for_data` và `/forecast` rỗng là kết quả đúng, không cần mock metric.

### 8.9. Tích hợp ESP32/PZEM thực tế — chỉ sau khi đủ điều kiện phần cứng

**Đọc mã firmware không chứng minh board đang chạy đúng firmware hoặc nguồn điện đã an toàn.** Firmware repo tại commit đối chiếu dùng `esp32-01` và topic như A.3, telemetry QoS 0, `seq` chỉ tăng khi đang kết nối. NTP chưa đồng bộ (`ts=0`) hoặc frame lỗi không tạo clean sample. Phải xem khoảng cách timestamp và coverage cùng log reconnect, không chỉ dựa seq. Bản tin relay_state/presence retained không chứng minh tiếp điểm hay hoạt động tức thời.

#### Kiểm tra mạng trước khi nối ESP32

```powershell
. {
    Get-NetIPAddress -AddressFamily IPv4 |
        Where-Object { $_.IPAddress -ne '127.0.0.1' -and $_.IPAddress -notlike '169.254.*' } |
        Select-Object InterfaceAlias, IPAddress, PrefixLength
    Get-NetTCPConnection -State Listen -LocalPort 1883 |
        Select-Object LocalAddress, LocalPort, OwningProcess
    Get-CimInstance Win32_Service -Filter "Name='mosquitto'" |
        Select-Object Name, State, PathName
    Get-CimInstance Win32_Process -Filter "Name='mosquitto.exe'" |
        Select-Object ProcessId, ExecutablePath, CommandLine
}
```

Nếu broker chỉ listen loopback, ESP32 qua Wi-Fi không kết nối được. File Mosquitto config trên GitHub có listener LAN nhưng chưa biết service thực tế dùng file nào. Xác định đúng config, IP LAN, ACL và firewall giới hạn mạng thử nghiệm Private, có xác thực. Không bật anonymous, mở port Internet, chia sẻ mật khẩu mặc định hay tắt firewall toàn bộ. Firmware cần broker host là IP LAN thật, không mặc định IP ví dụ. Backend trên PC vẫn có thể kết nối broker bằng 127.0.0.1.

#### Tạo workspace hardware riêng

Sau khi thành viên phần cứng xác nhận thiết bị/tên topic, kiểm tra nguồn cách ly phù hợp, bảo vệ/quy trình làm việc an toàn và điều kiện đo. Ưu tiên workspace sạch để đếm số mẫu mới. Không bật relay hoặc nối tải điện từ lệnh trong tài liệu này.

```powershell
. {
    $phase8Hardware = "D:\Study\KLTN\backups\phase8\hardware_$(Get-Date -Format yyyyMMdd_HHmmss_fff)"
    KPython phase8.py init --workspace "$phase8Hardware" --mode hardware --device-id esp32-01 --mqtt-host 127.0.0.1 --mqtt-port 1883 --mqtt-user backend
    KPython phase8.py create-user --workspace "$phase8Hardware" --username phase8_viewer
    Set-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_hardware.txt' -Value $phase8Hardware -Encoding utf8
    KPython phase8.py serve --workspace "$phase8Hardware" --host 127.0.0.1 --port 8010
}
```

Nếu có nhu cầu bảo toàn lịch sử legacy, chọn workspace **mới khác** và thêm `--source-db 'D:\Study\KLTN\App\energy-system\backend\energy.db'` vào lệnh init hardware. Công cụ backup read-only và migration additive, giữ snapshot; có thể từ chối khi nguồn không tương thích. Không chọn source DB đã là Phase 8 (có identity); không đổi nhãn để bỏ qua kiểm tra nguồn. Bản copy có lịch sử không đếm expected 60 như DB sạch.

Sau READY, khi thiết bị được vận hành an toàn theo quy trình của thành viên phần cứng, theo dõi log receiver. Terminal khác (B.1):

```powershell
. {
    $phase8Hardware = (Get-Content -LiteralPath 'D:\Study\KLTN\backups\phase8\active_hardware.txt' -Raw).Trim()
    KPython phase8.py report --workspace "$phase8Hardware"
    KPython phase8.py check-api --workspace "$phase8Hardware" --url http://127.0.0.1:8010 --username phase8_viewer
    KPython phase8.py grafana --workspace "$phase8Hardware"
    KPython phase8.py backup --workspace "$phase8Hardware"
}
```

Tạo datasource `KLTN_Phase8_Hardware` đúng working DB, import dashboard hardware, App server 8010, login đúng account. Nguồn `unverified` là chủ đích của pipeline, không tự sửa thành real. So sánh V/A/W/kWh/PF/Hz với số đọc phần cứng và thiết bị tham chiếu phù hợp, ghi rõ phương pháp và sai số. Thử reboot receiver/ESP32, mất kết nối có kiểm soát và ít nhất một khoảng đã đóng coverage >=80% khi thiết bị sẵn sàng. Không giả tạo sample để PASS.

#### Dùng App trên điện thoại / Expo Go

`127.0.0.1` trên điện thoại không phải PC. Xác nhận IPv4 LAN của PC, thiết lập broker/API/Grafana trên mạng riêng có kiểm soát. Chỉ khi cần LAN và đã kiểm tra firewall, bind API bằng `--host 0.0.0.0`, App nhập IP LAN thật + cổng profile. Với Expo web dùng origin khác mặc định, `phase8.py init` hỗ trợ `--allowed-origin` lặp lại cho origin chính xác (ví dụ localhost:8081 và địa chỉ LAN thực tế có cổng Expo). Nếu workspace đã tạo không phù hợp origin, lên kế hoạch workspace/config phù hợp, không sửa identity/device/database trong `phase8.json` để lách lỗi. Không dùng wildcard origin hoặc phơi API HTTP/MQTT không TLS ra Internet. Không thử điều khiển điện thật trong môi trường LAN chưa được bảo vệ.

### 8.10. Tiêu chí PASS riêng của Phase 8

| Mục | Bằng chứng cần có |
|---|---|
| 8A - môi trường và unit test | 56/56 Windows OK, doctor/pip check đạt |
| 8B - MQTT/SQLite/API simulation | READY, đếm đủ mẫu, RX outcome, report integrity, /health và check-api đúng workspace |
| 8C - App/Grafana live | Hai lần cập nhật rõ ràng, source/device/run_id đúng, ảnh hoặc Inspect Data |
| 8D - tổng hợp/backup/restart | Có khoảng >=720 giây hợp lệ, backup OK, restart không mất mẫu, xử lý late/duplicate đúng |
| 8E - ML review | 288 forecast, 3 metrics, đúng artifact V7 và ngày lịch sử, không trộn nguồn |
| 8F - hardware | Bản tin ESP32, đối chiếu phương pháp đo, timestamp, coverage, reconnect và UI |
| 8G - ML vận hành | Đủ dữ liệu V5, công bố đúng origin/device, verify, so với actual thu sau dự báo |
| 8H - relay/bảo vệ/EXP-05 | Nghiệm thu riêng theo kế hoạch phần cứng và đo độ trễ thực tế; ngoài phạm vi giám sát Phase 8 hiện tại |

Phase 8 chưa được xác nhận hoàn thành chỉ dựa vào bộ unit test hay báo cáo Linux. Lần kiểm tra mạng tại môi trường phát triển đã quan sát 720 mẫu accepted, 1 duplicate, 1 invalid và 2 presence; MQTT restart/reconnect, HTTP/WebSocket, 288 forecast/3 metric và 15 SQL query đạt theo validation của bộ phát hành. Đây không phải kết quả Mosquitto Windows, App/Grafana hoặc PZEM trên máy bạn.

---

<a id="d-kiem-thu-app"></a>
## D. KỊCH BẢN KIỂM THỬ TỪNG MÀN HÌNH APP

Mục này kế thừa cách kiểm thử của `cam_nang_test_app.md` nhưng áp dụng đúng phạm vi của Phase 8. Không sửa giao diện Expo trong tài liệu này. Các chức năng chưa được nối ở backend mới được ghi rõ, không thay bằng dữ liệu giả để hiện đủ thẻ.

### D.1. Đăng nhập, phân quyền và công tắc giám sát

| ID | Thao tác | Kỳ vọng |
|---|---|---|
| APP-01 | Mở App web, server 8008, đăng nhập user viewer của workspace | Login thành công, token đúng workspace; token server cũ bị từ chối |
| APP-02 | Mở Tổng quan lần đầu | Monitor mặc định tắt; trạng thái chờ/bật giám sát |
| APP-03 | F12 → Network, tắt monitor | WebSocket live và các query giám sát của Tổng quan/Lịch sử/Dự báo/Cảnh báo ngừng theo thiết kế; vẫn có thể có request của Cài đặt/Điều khiển, đăng nhập hay framework |
| APP-04 | Bật monitor khi simulator chạy | Nhận `/ws/live`, các màn hình giám sát query lại; giá trị và timestamp thay đổi |
| APP-05 | Đăng xuất, đổi profile 8009, đăng nhập lại | Token mới của review, không giữ phiên cũ |
| APP-06 | Thử token sai/hết hạn trên endpoint cần auth | HTTP 401 hoặc WS đóng 1008 theo API; không lộ secret |

Rate limit đăng nhập là một chức năng cần kiểm tra trên tài khoản thử nghiệm riêng, không cố thử nhiều mật khẩu trên tài khoản đang sử dụng. Không khởi động lại API để lách bảo vệ. API có bcrypt, JWT và giới hạn đăng nhập, nhưng điều đó không thay đánh giá TLS, phân quyền file, ACL hoặc kiểm thử bảo mật triển khai thực tế.

### D.2. Tổng quan (Overview) và live data

Trong khi simulator chạy (C.4 hoặc 8.3), kiểm tra V, A, W, kWh, PF, Hz, timestamp và trạng thái. Không bắt buộc giá trị phải bằng ví dụ trong tài liệu cũ; so sánh cùng mẫu với database hoặc API. `P` cần hợp lý so với `V × I × PF` trong mô phỏng. Điện năng e tăng trong một boot, có thể reset khi khởi động lại. Khi không có mẫu hoặc stale, giao diện phải thể hiện thiếu/độ cũ, không biến thành số đo 0 mới.

Backend v8 có `STALE_SECONDS=10` và trường age/stale; App cũ có logic stale/độ trễ riêng (cẩm nang cũ nêu 5 giây). Vì vậy ghi nhận thời điểm UI chuyển trạng thái thực tế, không áp một ngưỡng cũ làm tiêu chí cứng cho cả hai thành phần. Giá trị WebSocket latency hoặc thời gian refresh không phải EXP-05 latency từ điều kiện vật lý đến lần đầu hiển thị.

### D.3. Lịch sử (History), coverage và CSV

Chọn Hôm nay, 7 ngày, 30 ngày; đối chiếu với các khoảng accepted của đúng thiết bị. Với 60 mẫu, lịch sử 15 phút trống là bình thường. Chạy 8.6 để có khoảng đã đóng. Export CSV trên web, kiểm tra timestamp, P_avg, completeness khớp API. App mobile hiện có thể chỉ báo tạo nội dung, cần xác minh việc lưu file thật nếu nghiệm thu chức năng xuất file trên điện thoại.

Ngưỡng accepted của V5 là 80%; App cũ có nhãn chất lượng 90% và tổng tiêu thụ tính từ P_avg × 0,25h. Không đồng nhất 90% với ngưỡng được nhận của V5. Giá trị điện năng tính từ P_avg khi thiếu giây là **ước tính**; UI cũ có thể hiển thị 100% hoặc 0 khi chưa có dữ liệu, nên đối chiếu bảng `phase5_slot_quality` thay vì coi giá trị mặc định là kết quả đo. Biểu đồ history chỉ chứa khoảng accepted, không tự thêm số đo 0 cho slot thiếu. Nếu nhãn/UI gây hiểu nhầm, ghi nhận lỗi, không đánh dấu PASS phần diễn giải.

### D.4. Dự báo (Forecast) và Benchmark Metrics

Dùng review 8009 theo 8.7 để có dữ liệu ngay. Kiểm tra bảng 96 bước XGBoost, đường Naive và bảng metric. API/Grafana hỗ trợ ba model, App cũ chưa có đường ARIMA riêng. Đối chiếu với bảng Phase 7 đã nghiệm thu, ghi rõ ngày 13–14/10/2026 và nguồn fixture. Không coi tổng dự báo này là điện năng 24 giờ tới tính từ hiện tại tháng 12.

Với API live 8008 khi chưa đủ 42 ngày: dự báo trả rỗng/chờ dữ liệu là đúng. Nếu UI hiện 0 kWh/0 W hoặc khuyến nghị “an toàn” từ dữ liệu thiếu, ghi nhận vấn đề hiển thị; không kết luận nhà đang không tiêu thụ điện hoặc vận hành an toàn. Không dùng `mock_db.py` để tạo metrics giả.

### D.5. Cảnh báo (Alerts) và bất thường

Kiểm tra tab tải được sự kiện đúng profile, lọc/tìm kiếm/empty state hoạt động. Workspace simulation sạch có thể không có event, Phase 8 chưa nối đầy đủ bộ phát hiện bất thường và điều khiển legacy. Không yêu cầu event quá tải, night_load hoặc over_forecast tự xuất hiện trong mỗi lượt. Các quy tắc trong cẩm nang cũ (quá dòng/công suất, điện áp ngoài miền, tải đêm 00–05h, MAD sai số dự báo) là mục tiêu chức năng cần kiểm thử riêng. Giá trị ngưỡng firmware/API tham chiếu không phải mức tải an toàn được chứng nhận cho PCB hoặc gia đình.

### D.6. Điều khiển (Control) và cấu hình ngưỡng

Phase 8 chủ động không gửi lệnh điện. Với viewer, nút điều khiển phải được hạn chế; API POST relay/config/timeout trả 403. Nếu có tài khoản admin riêng của workspace thử nghiệm, API Phase 8 vẫn trả 409 cho yêu cầu điều khiển, không phát MQTT và không sửa dữ liệu. Kiểm tra bằng unit test hoặc HTTP trên môi trường mô phỏng, không thử lệnh nếu chưa xác nhận đang dùng đúng 8008 và `commands_enabled=false` ở `/phase8/status`.

Luồng cũ có kịch bản 3 bước gửi lệnh → thiết bị ACK → tiếp điểm phụ xác nhận, nhưng chưa được chuyển sang Phase 8. Nghiệm thu riêng bằng thiết bị thử hoặc mô hình phần cứng an toàn, phân biệt ACK với tiếp điểm thực, có timeout và xử lý mismatch. Không dùng `relay_state` trong telemetry hoặc phản hồi mock 200 ms để tuyên bố tiếp điểm PCB thật đã khớp. Không bật lại endpoint cũ để bỏ qua giới hạn này.

### D.7. Cài đặt, chẩn đoán và Grafana

Kiểm tra theme Light/Dark/System; thay server 8008/8009 có chủ đích; logout/login lại; refresh interval; UI desktop/mobile. Chẩn đoán so sánh boot/seq, RX outcome, timestamp gaps và độ mới. Tỷ lệ mất theo dải seq quan sát chỉ phản ánh dải đó; đặc biệt firmware QoS 0 không tăng seq khi offline, nên không thể dùng riêng metric này làm tỷ lệ mất gói toàn bộ.

Grafana bên trong App còn UID `kltn-smart-energy-v1`. Trong bản hiện tại, mở dashboard `p8-...` từ trình duyệt bằng C.3/8.4. Không đánh dấu tích hợp tab Grafana trong App đã PASS chỉ vì Grafana mở riêng thành công. Nếu sau này sửa App, cần nghiệm thu lại URL/UID động, UI, CORS và truy cập theo từng profile; tài liệu này không thực hiện thay đổi đó.

### D.8. Mất kết nối và khôi phục

Dừng simulator có kiểm soát rồi quan sát timestamp đứng, độ tuổi tăng và presence offline nếu publisher đã gửi; Ctrl+C có thể là đóng có kiểm soát, không mặc định là broker phát Last Will. Để xác minh LWT thực sự, thử ngắt publisher bất ngờ trong môi trường cô lập và chờ theo keepalive/protocol. Khi chạy lại simulator, boot đổi, seq bắt đầu lại, dữ liệu cũ không mất, dashboard nhận mẫu mới. Không chủ động ngắt Wi-Fi/broker dùng chung với thiết bị điện thật. Ghi rõ test nào là graceful stop, test nào là disconnect đột ngột.

---

<a id="e-xu-ly-su-co"></a>
## E. XỬ LÝ SỰ CỐ THƯỜNG GẶP

| Hiện tượng | Nguyên nhân cần kiểm tra | Cách xử lý |
|---|---|---|
| `Unable to connect to remote server` với `http://127.0.0` | URL chưa đầy đủ | Dùng `http://127.0.0.1:8008/health`; nếu còn lỗi, test cổng 8008 và log serve |
| Cổng MQTT 1883 mở nhưng không READY | TCP không thay xác thực/SUBACK | Kiểm tra user/password MQTT, ACL topic, broker thực tế |
| `WinError 32` / `ResourceWarning` trong test V7 | Connection SQLite chưa đóng | Dùng bản test đã sửa `contextlib.closing`; kiểm tra connection và file đang giữ |
| `YOUR_V5_WORKSPACE` / WinError 3 | Dùng đường dẫn mẫu chưa thay | Dùng file thật có đủ 42 ngày; `demo` không cần source DB |
| Verify báo thiếu workspace | Bước run trước thất bại | Dừng sau lỗi đầu tiên; không tạo thủ công manifest hoặc dự báo giả |
| `Workspace already exists` | init/prepare từ chối ghi đè | Tái dùng workspace cũ bằng serve/report hoặc đặt tên mới |
| `Config/database identity mismatch` | Ghép phase8.json với DB khác | Đọc lại đúng cặp file, không sửa run_id/source/device để lách |
| App báo 401 | Token sai profile/hết hạn | Đổi URL, logout/login đúng user workspace |
| App web WS không kết nối | Server/port/token/origin sai, monitor tắt | Kiểm tra /health, F12 Network, allowed origins, bật monitor |
| App điện thoại không tới localhost | localhost là điện thoại | Dùng IP LAN thật PC, cấu hình mạng riêng và bind API phù hợp |
| Không thấy phase8_dashboard.json trong ZIP | JSON sinh theo workspace | Chạy `phase8.py grafana --workspace ...` hoặc xem đường dẫn init in |
| Grafana không có bảng phase8_meta | Trỏ DB cũ/nhầm schema | Chọn đúng working.sqlite3, không chạy migration tùy tiện |
| Grafana có số nhưng đứng yên | Publisher đã dừng, nhầm UID/DS, dữ liệu cũ | Chạy C.4; kiểm tra age, run_id, Explore count; xem 8.5 |
| Explore có mẫu mới, chart trống/đứng | Time picker, time column, query format | Last 5m, refresh 5s, time series, epoch giây, Inspect Data |
| Grafana time lệch 7 giờ | Đã cộng UTC+7 vào epoch hoặc timezone sai | Giữ UTC lưu trữ, timezone Asia/Ho_Chi_Minh |
| `database is locked` / unable to open | Quyền service, transaction giữ lâu, DB path/WAL | Kiểm tra tiến trình, quyền đọc WAL/SHM, kết thúc transaction; không xóa sidecar |
| Aggregate 0 accepted | Khoảng còn mở hoặc <720 giây | Chờ đóng +30s, xem covered_seconds; chạy đủ lượt dài |
| Forecast live rỗng | Chưa đủ dữ liệu, coverage, nguồn, dirty slot hoặc expired | Xem report/forecast_status; dùng review để kiểm tra UI |
| Forecast review không có trên Last 24h | Mốc demo tháng 10 | Chọn 13–14/10/2026, đúng datasource review |
| Relay/config 403/409 | Chủ đích chặn điều khiển Phase 8 | Không bypass; nghiệm thu điều khiển riêng |

Cổng và tiến trình trên Windows có thể kiểm tra bằng lệnh chỉ đọc:

```powershell
. {
    Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.LocalPort -in 1883,3000,8000,8008,8009,8010,8081 } |
        Select-Object LocalAddress, LocalPort, OwningProcess
}
```

Không kill tiến trình theo PID chưa xác định, không tắt service dùng chung, không sửa DB cũ hoặc dùng lệnh reset/delete để làm sạch test. Lưu log lỗi, workspace ID, nguồn, timestamp và bước tái hiện.

<a id="f-nghiem-thu"></a>
## F. CHECKLIST NGHIỆM THU ĐỒ ÁN VÀ HỒ SƠ KẾT QUẢ

### F.1. Bảng kiểm thử theo phase

| ID | Hạng mục | Tiêu chí | Kết quả cần lưu |
|---|---|---|---|
| P1 | Môi trường | Import/pip/SQLite/MQTT PASS | Version, log MQTT |
| P2 | Simulator | 60/60 và 900/900 normal, năng lượng đúng, lỗi/reconnect | Publisher/receiver summary |
| P3 | Pipeline | Unit, raw/RX/clean, unique key, rollback, reboot | Report và log từng run |
| P4 | SQLite | 4 test, backup/migration/audit, 10 contracts | Snapshot/working và audit |
| P5 | Tổng hợp | 22 test, 8/5/2/1 demo, input không đổi | Report/verify, quality table |
| P6 | Grafana | 5 test, SQL lịch sử/live, UI cập nhật | Datasource/UID/time range và hai lần refresh |
| P7 | ML | 9 test, experiment/verify, 3×96, metrics cùng target | Manifest, metrics, model files |
| P8A | Tích hợp Windows | 56 test, MQTT/API đúng workspace | Test/doctor/check-api |
| P8B | Hiển thị live | App/Grafana cùng DB, timestamp mới | Report + ảnh/Inspect Data |
| P8C | Tổng hợp live | >=1 khoảng accepted, backup, restart | Quality, dirty slots, backup |
| P8D | ML review | 288 dự báo/3 metrics, đúng nguồn/ngày | Report review, dashboard |
| P8E | ESP32 thật | Telemetry, đối chiếu phép đo, mất/reconnect, boot, UI | Log và hồ sơ đo thiết bị |
| P8F | ML thực tế | Đủ lịch sử, dự báo trước actual, đánh giá lại | Artifact/actual/as-of và metric |
| P8G | An toàn & relay | Nghiệm thu độc lập phần cứng, tiếp điểm, timeout, EXP-05 | Biên bản thử nghiệm thực tế |

Trạng thái hiện tại xem B.3. Không tự đánh dấu PASS các mục đang chờ evidence. Khi kiểm thử xong, ghi ngày, commit, workspace, phiên bản, expected, actual và PASS/FAIL/PENDING/N/A có lý do. N/A chỉ dùng cho hạng mục không thuộc profile, không dùng để che lỗi.

### F.2. Mẫu ghi kết quả cho từng lần kiểm thử

```text
Test ID:
Ngày giờ (UTC+7):
Git commit:
Python / SQLite / MQTT / Grafana plugin versions:
Profile, device_id, source, workspace_id:
Database (path, không chứa secret):
Lệnh và điều kiện ban đầu:
Kỳ vọng:
Kết quả thực tế:
Trạng thái: PASS / FAIL / PENDING / N/A
Log/ảnh/file bằng chứng:
Giới hạn hoặc lỗi còn tồn tại:
```

### F.3. Dữ liệu gửi để nghiệm thu tiếp ngay lúc này

Vì Phase 7 đã đạt và vấn đề còn lại là Grafana không thay đổi, ưu tiên mục P8B (8.4–8.5) trước. Không cần tạo workspace mới để làm lại từ đầu nếu workspace hiện tại còn hợp lệ. Thu bằng chứng theo thứ tự:

1. Log 56 unit test Phase 8 (nếu chưa xác nhận).
2. `/health` 8008 và `phase8.py report` hai lần trong khi phát dữ liệu.
3. Grafana Explore: `phase8_meta` và count/latest/age ở hai mốc.
4. Ảnh dashboard đúng UID `p8-...`, datasource, Last 5 minutes/refresh 5s; ảnh App Tổng quan đã bật monitor.
5. Sau khi live đạt, test 31 phút, aggregate/backup/restart và review ML.
6. ESP32 khi sẵn sàng: thông tin listener LAN, firmware thực tế, log telemetry và hồ sơ an toàn/đo lường.

Không gửi password MQTT, mật khẩu API, JWT, api_secret.txt hoặc database chứa hash tài khoản/dữ liệu gia đình lên GitHub/chat không cần thiết. Repository được xác nhận public tại commit đối chiếu và còn chứa database/tệp thông tin xác thực. Cần luân chuyển thông tin xác thực đã công khai, loại bỏ dữ liệu nhạy cảm khỏi Git/lịch sử theo quy trình phù hợp; `.gitignore` không tự bỏ theo dõi file đã commit. Chưa thực hiện các thao tác đó trong tài liệu này.

<a id="g-nguon"></a>
## G. NGUỒN ĐỐI CHIẾU VÀ GIỚI HẠN

Tài liệu này được soạn dựa trên các nguồn của dự án, không phải xác nhận mới rằng toàn bộ chức năng đã chạy trên máy người dùng:

- Prompt gốc `# PROMPT TRIỂN KHAI BACKEND VÀ MACH.txt`: mục tiêu, thứ tự 8 phase, quy tắc dữ liệu và yêu cầu nghiệm thu.
- [cam_nang_test_app.md — commit 0c6b028](https://github.com/vinh7224/KLTN_App/blob/0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6/cam_nang_test_app.md): cấu trúc cẩm nang và các kịch bản App cũ.
- [Backend tại commit 0c6b028](https://github.com/vinh7224/KLTN_App/tree/0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6/energy-system/backend): kiểm tra tên file, CLI, schema và ràng buộc; [README Phase 5](https://github.com/vinh7224/KLTN_App/blob/0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6/energy-system/backend/README_PHASE5_VI.md), [README Phase 6](https://github.com/vinh7224/KLTN_App/blob/0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6/energy-system/backend/README_PHASE6_VI.md).
- `README_PHASE7_VI.md` và `README_PHASE8_VI.md` từ bộ phát hành đã cung cấp; kết quả Phase 7 Windows và các log Phase 1–5 do người dùng báo trước đó.
- [grafana_v8.py](https://github.com/vinh7224/KLTN_App/blob/0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6/energy-system/backend/grafana_v8.py), [App Grafana tab](https://github.com/vinh7224/KLTN_App/blob/0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6/app/src/app/(tabs)/grafana.tsx), [App settings](https://github.com/vinh7224/KLTN_App/blob/0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6/app/src/app/(tabs)/settings.tsx): nguyên nhân có thể nhầm UID và datasource.
- [Firmware](https://github.com/vinh7224/KLTN_App/blob/0c6b028a1de2c8feea1e6c8bbb7325e2060e01a6/energy-system/firmware/src/main.cpp), [Grafana SQLite plugin](https://grafana.com/grafana/plugins/frser-sqlite-datasource/), [Mosquitto config reference](https://mosquitto.org/man/mosquitto-conf-5.html): tham chiếu kỹ thuật đã dùng trong hướng dẫn Phase 6/8.

**Giới hạn soạn thảo:** Đây là cẩm nang Markdown riêng, không thay đổi source code, file cẩm nang cũ, database, cấu hình Mosquitto/Grafana hoặc GitHub. Lệnh được đối chiếu với mã nguồn/tài liệu ở commit nêu trên; không chạy lại tất cả bài test Windows trong lần soạn. Các kết quả đã báo trước đây và kỳ vọng thử nghiệm mới được tách riêng. Phase 6/8 vẫn cần evidence giao diện và phần cứng, không xác nhận triển khai điện dân dụng hay chất lượng ML trên số đo thật.

**KẾT THÚC CẨM NANG.**
