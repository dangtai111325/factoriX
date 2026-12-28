# Gửi dữ liệu tới MES, ERP và WMS

Chọn **Integrations → Outputs** khi FactoriX cần chủ động gửi giá trị, cảnh báo hoặc thông báo báo cáo. Nếu ứng dụng bên ngoài cần tự tra cứu lịch sử hoặc tải tệp, xem [cấp quyền đọc dữ liệu](tich-hop-du-lieu.md). Khóa API của ứng dụng, mật khẩu MQTT và khóa ký webhook có chức năng riêng. Không dùng chung các khóa này.

Tài khoản quản trị viên mở **Outputs** trên máy sẽ gửi dữ liệu. Nếu thiếu **Outputs** hoặc **Delivery Monitor**, kiểm tra quyền quản trị và các chức năng máy hiện tại cung cấp. Các bước dưới đây dành cho giao diện có **Preview payload** và **Send test**.

## Chọn một luồng gửi

| Nhu cầu | Trigger | Việc cần làm tại nơi nhận |
| --- | --- | --- |
| MES đọc nhiệt độ mỗi 5 giây | **On a schedule** với **Interval (ms)** là `5000` | Đọc `event = latest` và từng mục trong `items`. Kiểm `point_id`, `origin_id`, `acquired_at`, `quality`, `freshness` và `usable`. |
| WMS theo dõi thay đổi của bộ đếm | **When values change** | Mỗi lần gửi là toàn bộ nhóm điểm đã chọn. Dùng khóa nghiệp vụ riêng cho phiếu nhập kho. Cùng một mẫu vật lý có thể xuất hiện trong nhiều bản tin. |
| MES theo dõi trạng thái sự cố | **Alarm events** | Nhận `type = alarm.transition`. Ghép các lần kích hoạt, xác nhận và đóng theo `origin_id` và `incident_id`. Mỗi lần chuyển có `event_id` riêng. |
| ERP nhận thông báo báo cáo ca | **Report events** | Nhận `event = report.completed` hoặc `report.partial`. Kiểm `status` và `version`. `event_id` bằng `run_id`. Cần cấp riêng quyền tải đúng lần chạy và quyền nguồn liên quan. |

Nếu cần đối soát đủ mọi thời điểm đo, lưu và đọc lịch sử phù hợp. Latest lấy trạng thái gần nhất ở mỗi kỳ và có thể bỏ qua những thay đổi xảy ra giữa hai kỳ.

## Tạo bản nháp và xem ví dụ

1. Chọn **New output**, đặt tên dễ xác định dây chuyền, hệ đích và mục đích. Khi màn hình báo **No current outputs**, các đích trước đây đã bị thu hồi. **View revoked outputs** mở hồ sơ các đích này để đối soát.
2. Chọn **Webhook** với URL `https://` hoặc **MQTT** với URL `mqtts://`. Địa chỉ cần được phê duyệt từ máy gửi, gồm máy chủ, cổng và địa chỉ IP trả về khi phân giải tên. Giữ tên đăng nhập, mật khẩu và khóa ngoài URL.
3. Với MQTT, dùng topic cụ thể theo tiền tố hiển thị `factorix/<installation_id>/`. Tránh ký tự đại diện `+` và `#` hoặc topic trùng đăng ký đầu vào. Nếu broker yêu cầu xác thực, nhập cả tên đăng nhập và mật khẩu. Mặc định QoS 1. QoS 0 chỉ dùng cho Latest khi chấp nhận thiếu mẫu.
4. Chọn Trigger và từ 1 đến 50 nguồn, kiểm đúng máy phát sinh. Với Latest, đặt khoảng đọc 1.000–3.600.000 ms. Khi đặt **Deadband** bằng 2 và mốc thành công là 80, giá trị số 82 chưa vượt ngưỡng, 83 vượt ngưỡng. Chuỗi so theo nội dung. Đổi chất lượng, độ mới, đơn vị hoặc kiểu cũng có thể tạo bản tin.
5. Mở **Preview payload**. Chọn ví dụ phù hợp, dùng **Copy JSON** hoặc **Download schema** để thử ánh xạ. Khi có **Show manual replay**, bật tùy chọn và so sánh `event_id` và `replay`. Đây là mẫu cố định trên trình duyệt. Các thao tác này không đọc giá trị thật, không lưu đích và không gửi bản tin.
6. Chọn **Create draft** khi sẵn sàng lưu. Webhook hiển thị khóa một lần. Chuyển khóa vào kho bí mật của bên nhận. Đừng ghi vào nhật ký, biểu mẫu chia sẻ hay ảnh chụp.

**Kiểm số đếm và mã hàng.** Các phép đo số nguyên mới vượt độ lớn 9.007.199.254.740.991 được gửi bằng chuỗi thập phân. Đọc `"9007199254740993"` bằng kiểu số nguyên chính xác nếu nguồn là bộ đếm. Giữ nguyên `"0012"` khi nguồn là mã hàng. Cập nhật bên nhận để chấp nhận cả số nguyên JSON của cảnh báo cũ còn trong hàng chờ. Dùng trình đọc không làm tròn số lớn. Giá trị null, thiếu dữ liệu hay `usable = false` cần được xử lý riêng.

## Kiểm tra đích trước khi kích hoạt

1. Mở **Details → Send test** trên bản nháp và xác nhận. Thao tác này **có liên hệ đích thật** và gửi `event = integration.test`, `test = true`. Loại bản tin thử khỏi quy trình sản xuất. Theo **Track event** để xem kết quả. Một lần thử thành công chưa chứng minh dữ liệu thực đã được xử lý.
2. Sau khi đối soát, chọn **Activate**. Với Latest, bản chụp mới có thể được gửi ngay. Với cảnh báo hoặc báo cáo, lưu quy tắc hoặc mẫu trước khi tạo Output. Sau khi đã chọn đúng nguồn ở Output, quay lại **Event destinations** của quy tắc hoặc **Report destinations** của mẫu và chọn đích đang hoạt động hoặc tạm dừng. Lưu lại. Kiểm quyền ở cả hai nơi khi có thay đổi.
3. Tạo một tình huống nghiệp vụ đã được phép trong môi trường thử. Đối chiếu `event_id` với hồ sơ bên nhận và kết quả xử lý. HTTP 2xx xác nhận phản hồi tiếp nhận. PUBACK xác nhận broker nhận bản tin QoS 1. QoS 0 chỉ cho biết kết quả gửi cục bộ.
4. Trong **Delivery Monitor**, chọn đúng Output. Dán mã đầy đủ vào **Event or delivery ID**, bấm **Find** rồi mở **Details**. Đối chiếu từng mã lần thử, giờ, kết quả HTTP, kích thước và lịch thử tiếp. Bộ lọc **Failed** giúp xem cả những lần thử hay phát lại thất bại.

## Chống ghi trùng ở bên nhận

- Với webhook, kiểm thời gian và chữ ký trên chính xác các byte nhận được trước khi phân tích JSON. Đối chiếu header `X-Factorix-Event-Id` với `event_id` trong nội dung đã xác thực. Xem [quy tắc ký và hợp đồng v1](../docs/output-v1.md).
- Ghi nhận bền vững bằng khóa duy nhất gồm tài khoản và quy trình tiếp nhận đã cấu hình, `origin_id` và `event_id`. Chỉ trả HTTP 2xx sau khi ghi thành công. Nếu cùng mã đến lại, đối chiếu dữ liệu gốc, ghi nhận trùng và tránh lập phiếu thứ hai. Tách riêng để điều tra khi nội dung nghiệp vụ khác nhau.
- Retry tự động có thể lặp lại một bản tin ngay cả khi `replay = false`. **Replay** thủ công giữ mã sự kiện và đặt `replay = true`. Mỗi lần gửi có mã lần thử mới. Một snapshot MQTT mới có thể thay bản tin đang chờ, mang mã sự kiện mới và tiếp tục mức chờ hiện tại.
- [Ví dụ Python cục bộ](../tools/examples/output_v1_receiver.py) dùng mẫu cố định, khóa tạm và SQLite trong bộ nhớ. Chạy từ thư mục mã nguồn đã chuẩn bị thư viện Center. Không mở cổng hay liên hệ nơi nhận.

```sh
export PYTHONPATH=.:apps/center/src:apps/shared/src
python tools/diagnostics/output_v1.py --check
python tools/examples/output_v1_receiver.py
```

Kết quả mong đợi gồm một lần nhận mới, hai lần trùng, một bản tin thử bị bỏ qua và một dòng trong hộp nhận. Trước khi dùng thực tế, chuẩn bị lưu trữ bền vững, quản lý khóa, HTTPS và thao tác ghi nghiệp vụ có thể thực hiện lại an toàn.

## Xử lý sự cố

| Hiện tượng | Cách kiểm tra |
| --- | --- |
| Thử thành công, chưa có bản tin thật | Xem trạng thái ACTIVE, quyền nguồn, nhịp lấy mẫu, ngưỡng thay đổi và đích đã gắn ở quy tắc hoặc mẫu. Cột Live loại trừ Test và Replay. |
| Endpoint bị từ chối hoặc sai chứng chỉ | Kiểm DNS, máy chủ, cổng, IP được phép, chuỗi tin cậy, tên và hạn chứng chỉ. Giữ kiểm tra TLS. Với MQTT, kiểm thêm tài khoản và quyền broker. |
| HTTP 401/403 tại đích | Đối chiếu khóa ký riêng của webhook và quyền của bên nhận. Các lỗi cấu hình xác định có thể giãn nhịp lấy mẫu tối thiểu 5 phút. Xem mốc kiểm ở **Details** tại lần **Refresh** gần nhất. Sau khi sửa, **Send test** có thể giúp khôi phục ngay lịch đang hoạt động. |
| HTTP 408, 429 hoặc 5xx | Kiểm tình trạng bên nhận trước khi phát lại. Hệ thống có thể tự thử lại, đọc `Retry-After` theo giây hoặc ngày giờ HTTP và áp dụng trần 300 giây mỗi lần. Một lần thử kết nối đang chờ không giữ chỗ của bản tin Live đã đến hạn. |
| Không thể Replay | Cần đích ACTIVE cùng phiên bản cấu hình, delivery FAILED, chưa hết 24 giờ, dưới 20 lần thử, còn nội dung và quyền hiện hành. Test và QoS 0 không phát lại. Kiểm lý do ở **Details**. |
| Hàng chờ snapshot đầy | Kiểm những bản tin còn giữ nội dung và xử lý nguyên nhân lỗi. Ngưỡng 128 nội dung cho từng đích snapshot. Chỉ phát lại sau khi đối soát và kiểm chống trùng. Không dùng ngưỡng này để ước tính số sự kiện alarm hoặc report có thể giữ. |

**Pause** có thể hủy snapshot đang chờ. Các sự kiện alarm và report còn đủ điều kiện được giữ đến khi hết hạn. Đổi cấu hình nguồn có thể làm mất quyền gửi bản tin cũ. **Rotate secret** chỉ dùng với webhook DRAFT hoặc PAUSED sau khi đã hết lần gửi đang chạy và Test đang chờ. Thay khóa bên nhận ngay, khóa cũ hết hiệu lực. **Duplicate** tạo bản nháp riêng, không sao chép mật khẩu MQTT. Nếu cần thông tin MQTT mới, dùng **New output**. **Revoke** ngừng gửi vĩnh viễn và bỏ nội dung đang chờ. Lịch sử kết quả được giữ có giới hạn, thường tối đa 7 ngày từ lần cập nhật cuối. Dừng gửi không thu hồi dữ liệu đã đến nơi nhận.
