# Giai đoạn 5 — Tổng hợp công suất theo khoảng 15 phút

## 1. Phạm vi bàn giao

Bộ mã này tái sử dụng `clean_samples`, `agg_15min` và các view đang có trong dự án
`vinh7224/KLTN_App`. Thuật toán tổng hợp được kiểm thử với schema thực tế của repo
và pipeline Giai đoạn 3. Quy trình CLI làm việc trên một bản sao mới, có snapshot
đối chiếu; database được chỉ định làm nguồn chỉ được mở ở chế độ đọc.

Đây là bước triển khai và nghiệm thu thuật toán bằng database thử nghiệm. Mã không
tự thay thế `aggregate.py`, `scheduler.py`, API hay datasource Grafana đang vận hành.
Module `aggregate_v5.py` cung cấp hàm có thể tích hợp vào runner sau khi nghiệm thu.

Các file mới cần đặt cùng thư mục `energy-system/backend`:

| File | Vai trò |
|---|---|
| `aggregate_v5.py` | Schema chất lượng và thuật toán tổng hợp |
| `phase5.py` | Tạo bản sao, tổng hợp, báo cáo, kiểm tra bảo toàn đầu vào |
| `demo_phase5.py` | Ví dụ phần mềm được căn mốc UTC, có kết quả kiểm tra xác định |
| `test_aggregate_v5.py` | 18 nhóm unit/integration test cho thuật toán |
| `test_phase5_workflow.py` | 4 nhóm kiểm thử quy trình và đường dẫn |

Các thành phần đã có từ các giai đoạn trước được sử dụng tiếp:

- `common.py` và `db/schema.sql` từ dự án.
- `pipeline_v3.py` hiện hành, dùng trong bài kiểm thử tích hợp bản tin đến muộn.
- `db_phase4.py`, dùng lại các hàm backup, đọc chỉ đọc, fingerprint và SQL contract.

Không có dependency pip mới. Dùng `.venv` đã được xác nhận trên máy bạn.
Kết quả kiểm thử tại môi trường phát triển của bộ mã được ghi trong
`VALIDATION_PHASE5.txt`; kết quả trên Windows cần chạy và xác nhận riêng.

## 2. Quy tắc dữ liệu

### Khoảng UTC

Timestamp lưu là epoch UTC nguyên theo giây. Với một mẫu có thời điểm `ts`:

```text
slot = (ts // 900) * 900
khoảng = [slot, slot + 900)
```

Mẫu ở đúng `slot + 900` thuộc khoảng kế tiếp. Không cộng UTC+7 vào giá trị lưu trữ.
Giờ Việt Nam chỉ dùng để hiển thị. Các lệnh nhập ISO datetime yêu cầu `Z` hoặc
offset rõ ràng, ví dụ `2026-12-11T07:00:00+07:00`.

Chỉ tổng hợp khi `slot + 900 + grace_seconds <= as_of`. Grace mặc định 30 giây.
Ví dụ khoảng 00:00–00:15 UTC bắt đầu được xét từ 00:15:30 UTC. Grace giúp chờ các
mẫu sát ranh giới; mẫu đến sau grace vẫn có thể được nhận khi tính lại khoảng đó.

### Mẫu hợp lệ và nhiều dòng trong một giây

Một dòng được dùng cho tổng hợp phải có:

- Thiết bị hợp lệ; timestamp UTC nguyên dương.
- `boot` và `seq` nguyên trong miền uint32.
- `flag = 0` và công suất `p` là số hữu hạn, không âm.

Phần kiểm tra vật lý đầy đủ của điện áp, dòng điện, PF và JSON đã thuộc pipeline
Giai đoạn 3. Giai đoạn 5 kiểm tra lại những trường cần cho phép tổng hợp; nó không
chứng nhận lại nguồn đo hoặc độ chính xác của cảm biến.

Với cùng thiết bị và cùng giây:

1. Các dòng hợp lệ có cùng công suất được tính thành một giây.
2. Nếu có các công suất hợp lệ khác nhau, loại cả giây đó khỏi phép tổng hợp và
   tăng `conflicting_seconds`.
3. `same_second_extra_rows` đếm số dòng hợp lệ dư theo timestamp, bao gồm các nhóm
   xung đột. Chỉ số này không được diễn giải thành số MQTT duplicate.

Không sửa hoặc xóa mẫu đầu vào. `p = 0` là dữ liệu hợp lệ, khác với mẫu bị thiếu.
Dòng không có thiết bị/thời điểm sử dụng được được thống kê ở `unassigned_rows`.
Dòng có thiết bị/thời điểm nhưng lỗi power/flag/boot/seq được đếm vào
`rejected_rows` của khoảng tương ứng.

### Coverage và công suất trung bình

```text
N = số giây có mẫu hợp lệ, không xung đột
coverage = N / 900
p_avg = tổng công suất của các giây được chọn / N
```

Khoảng đủ điều kiện khi `N >= 720`. So sánh bằng số giây nguyên; không làm tròn
coverage trước khi xét ngưỡng. Không dùng 900 làm mẫu số tính trung bình khi thiếu
mẫu, không nội suy và không điền công suất 0 cho giây bị thiếu.

`agg_15min` chỉ chứa khoảng đủ điều kiện. Các khoảng còn lại được ghi trong bảng
chất lượng với trạng thái `insufficient` hoặc `empty`. Điều này còn bảo vệ hàm
dự báo hiện tại vốn có truy vấn lấy khoảng mới nhất mà không lọc coverage.

### Phân biệt công suất và điện năng

| Trường | Công thức và cách diễn giải |
|---|---|
| `p_avg_observed_w` | Trung bình công suất của những giây có mẫu được chọn, đơn vị W |
| `energy_observed_nominal_kwh` | `sum(P_s) / 3_600_000`; tổng đóng góp danh định, giả định mỗi mẫu đại diện 1 giây |
| `energy_estimated_kwh` | `p_avg_observed_w / 4000`; ngoại suy trung bình quan sát ra toàn khoảng 900 giây |
| `energy_full_nominal_kwh` | Chỉ có giá trị khi đủ 900 giây; vẫn dựa trên giả định danh định 1 giây/mẫu |

Ví dụ công suất 1.000 W: 900 giây cho 0,250 kWh; 720 giây có mẫu cho tổng danh định
0,200 kWh, trong khi ngoại suy toàn khoảng vẫn là 0,250 kWh. Hai đại lượng không
được coi là một khi thiếu dữ liệu.

Khoảng rỗng có công suất trung bình và điện năng ngoại suy là NULL. Tổng các đóng
góp có mẫu bằng 0 vì không có mẫu; điều này không chứng minh thiết bị thực tế
tiêu thụ 0 kWh trong khoảng trống đó.

Không dùng tổng danh định này để khẳng định bằng chính xác hiệu bộ đếm `e` của
simulator/ESP32. Bộ đếm có cách tích phân theo thời gian và có thể reset qua boot;
mẫu tức thời 1 Hz cũng không phải phép đo liên tục chính xác tuyệt đối.

View cũ `telemetry_15min` được giữ nguyên. Trường `energy_kwh` của view cũ được tính
bằng `ROUND(p_avg * 0.25 / 1000, 4)`, do đó là ước tính toàn khoảng khi coverage
dưới 100%. View mới `telemetry_15min_v5` cung cấp các trường rõ nghĩa bên trên,
cùng coverage và trạng thái; ở Giai đoạn 6 cần dùng nhãn điện năng phù hợp.

## 3. Schema và tính lặp lại

`agg_15min` giữ nguyên đúng năm cột:

```text
device_id, slot, p_avg, n_samples, completeness
PRIMARY KEY(device_id, slot)
```

`n_samples` là N, `completeness` là N/900. Giá trị power/coverage được lưu với độ
chính xác số thực của SQLite, chỉ định dạng làm tròn khi in báo cáo.

Bổ sung `phase5_slot_quality` và view `telemetry_15min_v5` với các trường:

```text
device_id, slot, source, input_rows, valid_rows, rejected_rows,
same_second_extra_rows, conflicting_seconds, covered_seconds,
missing_seconds, coverage, status, p_avg_observed_w,
energy_observed_nominal_kwh, energy_estimated_kwh, energy_full_nominal_kwh
```

Không thêm cột vào bảng cũ hoặc thay định nghĩa view cũ. Legacy chưa có cột nguồn
được ghi là `unverified`. Nếu có cột nguồn nhưng giá trị trống hoặc nhiều nguồn
khác nhau cho cùng thiết bị, chương trình dừng và yêu cầu kiểm tra dữ liệu. Nó
không tự gán dữ liệu cũ thành dữ liệu đo vật lý.

Ghi kết quả bằng UPSERT theo `(device_id, slot)`. Chạy lại cùng dữ liệu và phạm vi
không tạo dòng trùng và báo `changed_rows = 0`. Nếu một khoảng được yêu cầu tính
lại không còn đạt ngưỡng, chỉ bản tổng hợp của thiết bị/khoảng đó bị loại khỏi
`agg_15min`. Bảng chất lượng vẫn giữ kết quả thiếu/rỗng. Các cập nhật tổng hợp và
chất lượng nằm trong cùng một transaction; lỗi gây rollback toàn bộ lần chạy.

### Phạm vi và dữ liệu đến muộn

Mặc định tính lại toàn bộ các khoảng đã đóng trong dải timestamp đang có của từng
thiết bị. Các khoảng trống bên trong dải này cũng được báo cáo. Không suy luận
thiết bị phải hoạt động trước mẫu đầu tiên hoặc sau mẫu cuối cùng.

Dùng `--start` và `--end` để chỉ định dải UTC `[start, end)` cần tính lại. Cả hai
mốc phải căn 15 phút. Cách này xử lý cả khoảng cũ ngoài năm khoảng gần nhất, phù
hợp hơn giới hạn cũ 75 phút so với timestamp trễ tối đa 24 giờ ở pipeline hiện có.
Giới hạn mặc định 10.000 khoảng/lần trên tổng các thiết bị nhằm chặn phạm vi quá
lớn do nhập sai; có thể chia thành nhiều dải hoặc tăng `--max-slots` có chủ đích.

Nếu toàn bộ mẫu của thiết bị đã bị xóa nhưng còn lịch sử chất lượng, phải chỉ định
dải thời gian để tính lại. Chương trình giữ nguồn đã biết và loại kết quả tổng hợp
cũ không còn đủ mẫu trong dải đó. Phạm vi tự suy ra có thể thu hẹp khi dữ liệu đầu
hoặc cuối lịch sử bị xóa; các khoảng ngoài dải mới cần được chọn rõ khi tính lại.

CLI dùng snapshot cố định, không tự đồng bộ mẫu mới từ database nguồn. Nếu nguồn
nhận thêm bản tin sau khi backup, tạo workspace mới từ database nguồn cập nhật.
Ví dụ late-arrival trong unit test gọi trực tiếp `pipeline_v3.process()` và hàm
tổng hợp trên database tạm để kiểm tra chuyển đổi 719 → 720 giây.

## 4. Thực hiện trên Windows

### Bước 1 — Chép mã và chạy kiểm thử

Giải nén năm file Python mới vào:

```text
D:\Study\KLTN\App\energy-system\backend
```

Trong PowerShell đang kích hoạt `.venv`:

```powershell
Set-Location "D:\Study\KLTN\App\energy-system\backend"
python -m unittest -v test_aggregate_v5 test_phase5_workflow
```

Mong đợi `Ran 22 tests ... OK`. Thời gian thực tế tùy máy. Các test chỉ tạo database
tạm, không cần bật Mosquitto hoặc chạy simulator.

### Bước 2 — Chạy bộ ví dụ có đáp án xác định

```powershell
$phase5Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$phase5Root = "D:\Study\KLTN\backups\phase5"
$phase5Demo = Join-Path $phase5Root "demo_$phase5Stamp"

python demo_phase5.py --workspace "$phase5Demo"
if ($LASTEXITCODE -ne 0) { throw "Phase 5 demo failed; inspect the error above." }
```

Đây là dữ liệu do phần mềm tạo để kiểm thử thuật toán, không phải kết quả MQTT hay
đo phần cứng. Chạy vài giây, không phải chờ 2 giờ theo timeline trong fixture.

Kết quả xác định của tám khoảng đã đóng:

| UTC ngày 11/12/2026 | Tình huống | Giây hợp lệ | Trạng thái |
|---|---|---:|---|
| 00:00 | 900 mẫu 1.000 W | 900 | accepted |
| 00:15 | Đúng ngưỡng 80% | 720 | accepted |
| 00:30 | Thiếu một giây so với ngưỡng | 719 | insufficient |
| 00:45 | Hoàn toàn không có mẫu | 0 | empty |
| 01:00 | 900 giây + một dòng cùng giây/cùng power | 900 | accepted |
| 01:15 | 900 giây + một dòng cùng giây/khác power | 899 | accepted |
| 01:30 | 718 giây tốt + bốn dòng lỗi | 718 | insufficient |
| 01:45 | 900 mẫu công suất 0 | 900 | accepted |

Một mẫu trong khoảng 02:00 chưa được tổng hợp tại mốc kiểm tra 02:00:35 UTC.
Mong đợi các dòng cuối:

```text
SYNTHETIC INPUT ROWS: 5764
EXPECTED CLOSED SLOTS: 8; ACCEPTED: 5; INSUFFICIENT: 2; EMPTY: 1
OPEN SLOT EXCLUDED: yes
SECOND RUN CHANGED ROWS: 0
RESULT: PHASE5 DEMO PASSED
```

### Bước 3 — Dùng lại dữ liệu MQTT normal900 đã có

Theo log đã xác nhận trên máy bạn, nguồn đã qua Giai đoạn 4 là:

```text
D:\Study\KLTN\backups\phase4\sim900_review\working.sqlite3
```

Tạo một thư mục mới; giữ các snapshot và working của Giai đoạn 4 làm mốc đối chiếu:

```powershell
$phase5Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$phase5Work = "D:\Study\KLTN\backups\phase5\normal900_$phase5Stamp"
$phase5Source = "D:\Study\KLTN\backups\phase4\sim900_review\working.sqlite3"

python phase5.py prepare --source "$phase5Source" --workspace "$phase5Work"
if ($LASTEXITCODE -ne 0) { throw "Phase 5 prepare failed; stop here." }

python phase5.py run --workspace "$phase5Work"
if ($LASTEXITCODE -ne 0) { throw "Phase 5 aggregation failed; stop here." }

python phase5.py report --workspace "$phase5Work"
if ($LASTEXITCODE -ne 0) { throw "Phase 5 report failed; stop here." }

python phase5.py verify --workspace "$phase5Work"
if ($LASTEXITCODE -ne 0) { throw "Phase 5 input verification failed; stop here." }

python phase5.py run --workspace "$phase5Work"
if ($LASTEXITCODE -ne 0) { throw "Phase 5 repeat run failed; stop here." }
```

Workspace mới có `snapshot.sqlite3`, `working.sqlite3` và `phase5_manifest.json`.
Các lệnh dùng đường dẫn `--workspace` rõ ràng, không phụ thuộc sự khác nhau giữa
LOCALAPPDATA của PowerShell và Python Microsoft Store.

Mong đợi giữ nguyên 900 `clean_samples`, 902 `raw_samples`, 902 `rx_log`, cùng
các bảng đầu vào khác. Các giá trị này áp dụng cho nguồn `normal900` đã được báo
cáo trước đây; chương trình kiểm tra fingerprint so với snapshot vừa tạo.

Số khoảng accepted phụ thuộc timestamp thực tế. 900 mẫu liên tiếp có thể bị chia
giữa hai khoảng UTC: ví dụ 450 + 450 thì không khoảng nào đạt 80%. Đây không phải
lỗi mất dữ liệu. Bộ ví dụ ở bước 2 đã kiểm tra độc lập trường hợp 900/900 được căn
mốc. Không dịch timestamp hoặc nhân bản mẫu để ép normal900 thành một khoảng đầy.

Với dữ liệu nguồn đã đóng từ lâu và không thay đổi, lần `run` thứ hai phải có
`changed_rows: 0`. Nếu chạy trên dữ liệu vừa sát ranh giới thì as_of tăng có thể làm
thêm khoảng đủ điều kiện; dùng cùng `--as-of` khi cần so sánh lặp lại tuyệt đối.

### Bước 4 — Cách tính lại một dải rõ ràng (khi cần)

Ví dụ dưới đây dùng chính dữ liệu demo có timestamp đã biết, không yêu cầu chạy
thêm để nghiệm thu nếu bước 2 đã đạt:

```powershell
python phase5.py run --workspace "$phase5Demo\review" --start "2026-12-11T00:00:00Z" --end "2026-12-11T02:00:00Z" --as-of "2026-12-11T02:00:35Z"
```

`--device-id` có thể giới hạn một thiết bị. Tên thiết bị chưa từng có dữ liệu sẽ
bị từ chối thay vì in kết quả thành công với 0 khoảng.

## 5. Tương thích và giới hạn nghiệm thu

- Tên và cấu trúc cột `agg_15min`, các view cũ và truy vấn API/ML được giữ nguyên.
- `verify` đối chiếu nội dung tất cả bảng cũ với snapshot, trừ `agg_15min` là đầu ra
  được phép tính lại. Nó còn kiểm tra sự thống nhất giữa aggregate và quality của
  các khoảng đã xử lý. Việc giữ nguyên aggregate ngoài phạm vi có unit test riêng.
- `prepare` không ghi nguồn; `run` chỉ ghi kết quả trên working copy đã được nhận
  diện. CLI từ chối input bản sao đã bị sửa so với snapshot.
- Core có kiểm tra nguồn theo thiết bị; API `/history` cũ vẫn chưa lọc thiết bị.
  Vì vậy không coi thử nghiệm này là nghiệm thu giao diện đa thiết bị.
- Dùng runner Phase 5 độc lập. Scheduler hiện có còn gọi thuật toán cũ và có tác
  vụ dọn raw; việc nối runner mới vào hệ thống vận hành cần thực hiện ở bước tích hợp.
- Kết quả SQL contract không thay cho kiểm thử HTTP/WebSocket, App hoặc dashboard.
- Đây là cơ chế backfill/tính lại theo dải, chưa phải bộ lập lịch incremental live.

## 6. Lỗi thường gặp

| Thông báo/tình huống | Xử lý |
|---|---|
| Thư mục workspace đã tồn tại | Chọn tên mới có timestamp; giữ bản cũ |
| `No module named db_phase4` hoặc `pipeline_v3` | Đặt các file Giai đoạn 3/4 đã kiểm thử cùng thư mục backend; chạy tại đó |
| Không tìm thấy file nguồn | Dùng đúng đường dẫn đã in trong báo cáo Giai đoạn 4; kiểm tra source đã tồn tại |
| `Mixed sources` | Kiểm tra dữ liệu; chọn nguồn thử nghiệm có provenance nhất quán, không tự sửa nhãn để bỏ qua kiểm tra |
| `Copied input changed` | Bản thử nghiệm đã bị sửa; tạo workspace mới từ nguồn phù hợp, giữ bản đang có để đối chiếu |
| `start/end must align` | Dùng mốc :00, :15, :30 hoặc :45, giây bằng 00 và timezone rõ ràng |
| `database is locked` | Kiểm tra công cụ đang giữ transaction trên working copy; kết thúc transaction rồi thử lại |
| `accepted_slots: 0` | Xem coverage theo từng khoảng; có thể tất cả đều thiếu 720 giây hoặc còn đang mở |
| `source=unverified` | Dữ liệu cũ thiếu thông tin nguồn; giữ nhãn này, không tự coi là dữ liệu thật |

## 7. Tiêu chí hoàn thành trên máy Windows

1. 22 unit/integration/workflow test đều `OK`.
2. Demo có 8 khoảng đã đóng: 5 accepted, 2 insufficient, 1 empty; mẫu trong khoảng
   đang mở được loại đúng; chạy lặp lại có `changed_rows = 0`.
3. Database normal900 được backup và tổng hợp trên workspace mới thành công.
4. `verify` báo bảo toàn đầu vào, SQL contracts và integrity đều đạt.
5. Lần tổng hợp lại cùng dữ liệu/phạm vi/mốc đánh giá không thay đổi kết quả.
6. Báo cáo vẫn phân biệt simulation/unverified và phân biệt W với các loại kWh.

Gửi lại phần kết quả unit test, các dòng tổng kết demo và report/verify/lần run thứ
hai của normal900 để đối chiếu. Sau đó mới chuyển sang Giai đoạn 6 — Grafana.
