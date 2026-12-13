# SmartEnergy Studio — KLTN

Phần mềm giám sát năng lượng độc lập chạy cục bộ trên Windows, phát triển từ đồ án `vinh7224/KLTN_App`. Phiên bản thử nghiệm 0.1.0 tích hợp dữ liệu mô phỏng, kiểm tra bản tin, SQLite, tổng hợp 15 phút và các dashboard Grafana đã xây dựng trong Giai đoạn 1–6.

**Không phải phiên bản đo điện dân dụng đã được kiểm chứng.** Chưa triển khai các mô hình dự báo Giai đoạn 7 hay tích hợp PCB/relay Giai đoạn 8. Không gửi lệnh điều khiển, không tự nhận dữ liệu mô phỏng là dữ liệu thật. Không sửa repository cũ.

## Khởi chạy trên Windows

Giải nén thư mục `KLTN_SmartEnergy` ở vị trí riêng, ví dụ `D:\Study\KLTN\KLTN_SmartEnergy` (không nằm trong `App` cũ). Python 3.10+ đã có sẵn; nên dùng Python với SQLite đã vá lỗi WAL-reset (máy bạn đã xác nhận SQLite 3.55.0). Không yêu cầu cài thêm package ở chế độ nội bộ, demo và đọc SQLite. Sử dụng `.venv` hiện có nếu đang kích hoạt; `Start.cmd` ưu tiên `.venv` riêng trong project nếu tồn tại.

- Mở `Demo.cmd` để xem bộ dữ liệu thử nghiệm có 8 khoảng 15 phút, 5 đạt, 2 thiếu, 1 rỗng. Không cần broker hay Grafana.
- Mở `Start.cmd` để chạy chế độ mô phỏng nội bộ. Nhấn **Bắt đầu mô phỏng** trên dashboard để phát mẫu 1 Hz vào pipeline V3, xem chart và chọn **Dừng** khi cần. Dữ liệu lưu trong `data/studio.sqlite3`. Chế độ này gọi pipeline trực tiếp, **không đi qua MQTT**.
- Nếu trình duyệt không tự mở, vào `http://127.0.0.1:8765/`. Dùng đúng địa chỉ 127.0.0.1, không dùng localhost (kiểm tra Host để tránh truy cập chéo). Đóng cửa sổ terminal hoặc Ctrl+C để dừng máy chủ. Không khởi chạy hai instance cùng port hoặc cùng database ghi.
- Nếu cổng đang bận: `python app.py --demo --port 8766`.

Mọi trang và tài nguyên đều nằm trong project; không có CDN hay dịch vụ cloud. Giao diện có refresh 2 giây, giới hạn 1.800 điểm gốc khi hiển thị phạm vi dài (lấy thưa, không nội suy), biểu đồ công suất, coverage, chất lượng, nhật ký, dữ liệu dự báo đã lưu và chức năng sao lưu. Chỉ bind HTTP trên loopback; không đưa port ra internet/LAN. Không có hệ thống đăng nhập đa người dùng.

### Mở database Giai đoạn 5 hiện có (chỉ đọc)

```powershell
Set-Location "D:\Study\KLTN\KLTN_SmartEnergy"
python app.py --view "D:\Study\KLTN\backups\phase5\demo_20261212_020656\review\working.sqlite3"
```

Hoặc `--view "D:\Study\KLTN\backups\phase5\normal900_20261212_020730\working.sqlite3"`.
Database cũ `energy.db` có thể xem bằng `--view`, không chạy migration hay ghi vào đó. Nếu thiếu cột `source`, giao diện hiển thị `unverified`; nếu không có view V5, chất lượng theo khoảng hiển thị chưa có dữ liệu. SQLite WAL có thể cần quyền truy cập sidecar khi mở file đang hoạt động. Không tự xóa WAL/SHM. Các nút ghi, sao lưu, tổng hợp bị khóa trong chế độ xem.

### Chế độ MQTT độc lập (cần kiểm thử trên Windows)

Dừng ứng dụng đang chạy trước. Dùng `.venv` đã có paho-mqtt 2.1.0 hoặc cài vào môi trường riêng:

```powershell
python -m pip install -r requirements-mqtt.txt
python app.py --mqtt
```

Mặc định broker loopback `127.0.0.1:1883`, username `backend`. Dùng biến môi trường MQTT_HOST, MQTT_PORT, MQTT_USER nếu cần; nhập mật khẩu qua getpass, không lưu mật khẩu trong repo. Chờ trạng thái `mqtt-ready`. Trong terminal khác sử dụng `simulator_v2.py` đã nghiệm thu từ project gốc:

```powershell
Set-Location "D:\Study\KLTN\App\energy-system\backend"
.\.venv\Scripts\Activate.ps1
python simulator_v2.py --count 120 --seed 42
```

Chỉ đăng ký `energy/diagnostics/phase2/+/samples` và `.../presence`, QoS 1, ACK sau commit; không đọc topic firmware thật hay gửi relay. Lưu vào `data/mqtt.sqlite3` tách khỏi `data/studio.sqlite3`. Dữ liệu lịch sử ở các lần chạy trước được giữ nguyên. Kiểm tra số dòng tăng thêm, không mặc định tổng số là 120 nếu file đã có dữ liệu. Chế độ này dựa trên callback Paho V2 tương thích pipeline V3 nhưng chưa được kiểm thử kết nối broker trong môi trường tạo gói. Không dùng MQTT plaintext trên mạng không tin cậy.

### Tổng hợp và sao lưu

Chỉ chế độ nội bộ/MQTT có quyền ghi. Thuật toán dùng nguyên `aggregate_v5.py`, coverage tối thiểu 720/900 giây, grace 30 giây; tự tính khi mốc đóng thay đổi (nội bộ) hoặc quét 30 giây (MQTT). Nút tổng hợp tính lại các khoảng đã đóng thuộc phạm vi quan sát trong khoảng 97 slot gần nhất (xấp xỉ 24 giờ + 15 phút), không tự backfill toàn bộ lịch sử. Không có chính sách tự xóa dữ liệu. Khi muốn kiểm thử backfill dài hạn sử dụng công cụ Giai đoạn 5 đã có trên bản sao. Không coi 0 W là thiếu dữ liệu. Bộ đếm e theo từng phiên mô phỏng; không dùng nó như tổng điện năng gia đình qua nhiều boot.

Nút **Sao lưu** sử dụng SQLite Backup API, tạo file mới trong `data/backups/`, kiểm tra integrity. Không ghi đè file cũ. Không commit `data/`, file SQLite, logs, mật khẩu hay virtualenv lên GitHub.

### Grafana

Thư mục `grafana/` chứa ba JSON dashboard Giai đoạn 6 giữ nguyên. Chúng cần Grafana + plugin `frser-sqlite-datasource`, datasource riêng ở chế độ `mode=ro`, Attach Limit=0. Import thủ công và ánh xạ đúng DB:

- `phase6_demo.json`: `data/demo.sqlite3` (sau khi chạy Demo.cmd), 07:00–09:00 giờ VN 11/12/2026.
- `phase6_normal900.json`: bản sao Phase 5 normal900 ở đường dẫn trên, 23:15–23:45 giờ VN 11/12/2026.
- `phase6_live.json`: `data/mqtt.sqlite3`, Last 5 minutes, refresh 5s. Không gắn dashboard MQTT cho dữ liệu mô phỏng nội bộ để tránh nhãn nguồn sai.

Không chạy `start_all.ps1` của project cũ. Không đổi datasource cũ. Phần hiển thị Grafana trực tiếp vẫn cần xác nhận theo Giai đoạn 6.

## Kiểm thử

```powershell
python -m unittest discover -s tests -v
```

7 test tự động: fixture 5/2/1; local simulator; backup và read-only; provenance unverified; pipeline → 720/900 → tổng hợp idempotent; HTTP API và session local; chặn ghi energy.db. Kết quả thực tế xem `VALIDATION.txt`. Trên Windows cần chạy lại và quan sát UI. Trình duyệt headless trong môi trường tạo gói bị chính sách quản trị chặn localhost; chưa nghiệm thu hiển thị trình duyệt và chưa kết nối broker trực tiếp. Không có kết quả ML giả.

## Đưa lên GitHub — repository mới, riêng tư

Tên đề xuất `vinh7224/KLTN_SmartEnergy`. Project mới không chứa `.git`, không chứa dữ liệu nhạy cảm. Kết nối GitHub hiện tại không có quyền/chức năng tạo repository mới, vì vậy cần thực hiện bước tạo repo bằng tài khoản của bạn.

Nếu Git và GitHub CLI chưa cài, cài trên Windows (mở terminal mới sau khi cài):

```powershell
winget install --id Git.Git -e
winget install --id GitHub.cli -e
```

Kiểm tra `git --version`, `gh --version`, sau đó:

```powershell
Set-Location "D:\Study\KLTN\KLTN_SmartEnergy"
gh auth login
powershell -NoProfile -ExecutionPolicy Bypass -File .\Publish-GitHub.ps1
```

Script sẽ kiểm tra danh sách file được stage, yêu cầu gõ YES, tạo repository **Private** và push commit đầu tiên. Nếu tên đã tồn tại, không ghi đè; chọn tên khác qua `-Repository "vinh7224/KLTN_SmartEnergy_V2"`. Git cần user.name và user.email của chính bạn; nếu commit lỗi, cấu hình Git theo hướng dẫn Git và tiếp tục thủ công. Không gửi token/mật khẩu vào chat.

Cách khác: mở https://github.com/new, tạo repo trống Private tên `KLTN_SmartEnergy` (không chọn README/gitignore/license), rồi tại thư mục project mới:

```powershell
git init -b main
git add .
git status --short
git commit -m "Initial SmartEnergy Studio MVP"
git remote add origin https://github.com/vinh7224/KLTN_SmartEnergy.git
git push -u origin main
```

Kiểm tra danh sách `git status --short` trước khi commit. Không thêm bất kỳ file secret/data nào ngoài source đã bàn giao. Chỉ chạy phương án thủ công nếu chưa chạy script hoặc đã kiểm tra trạng thái git/remote. Không chạy cả hai cách nếu đã thành công.

## Cấu trúc mã nguồn

- `app.py`, `studio.py`, `web/`: giao diện web cục bộ, HTTP API, điều phối local simulator, MQTT, viewer, backup.
- `pipeline_v3.py`, `aggregate_v5.py`: giữ nguyên các file thuật toán đã kiểm thử từ Giai đoạn 3/5.
- `common.py`, `db/schema.sql`: lớp tương thích SQLite cho project mới, bỏ toàn bộ bí mật hardcode, bảo toàn các bảng và view cũ dùng trong thử nghiệm.
- `grafana/`: ba dashboard Giai đoạn 6.
- `tests/`: các kiểm thử độc lập của phần mềm.
- `Start.cmd`, `Demo.cmd`, `Publish-GitHub.ps1`: chạy Windows và tạo repository mới.

## Giới hạn và lộ trình

Phiên bản MVP chưa là ứng dụng đóng gói EXE; chạy bằng Python và trình duyệt trên Windows. Chưa kiểm thử toàn bộ thiết bị thực, App React Native, phần đo lường hoặc an toàn điện. Giai đoạn 7 bổ sung training, đánh giá theo thời gian và dự báo 96 bước, Giai đoạn 8 mới tích hợp phần cứng và production. Cần hoàn thành nghiệm thu Grafana nếu muốn xác nhận toàn bộ Giai đoạn 6. Không nhập nguồn dữ liệu cũ chưa xác minh vào bộ huấn luyện thực nghiệm một cách tự động.
