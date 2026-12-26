# Đọc dữ liệu và chuyển sự kiện từ FactoriX

Bắt đầu trên đúng máy sẽ phục vụ ứng dụng. **Edge** có thể đọc giá trị tại chỗ dù đường truyền về Center gián đoạn. **Center** phục vụ bản sao đã nhận. Hãy lưu cả mã máy phát sinh và mã điểm. Tên thiết bị có thể trùng giữa hai nhà máy.

## Cấp quyền cho một ứng dụng

1. Trong **Integrations → API Explorer**, tìm nguồn theo đường dẫn tài sản. Đối chiếu origin, kiểu dữ liệu, đơn vị, mã điểm và tình trạng lịch sử. Phân biệt tín hiệu với trường đầu ra của Model.
2. Khi ứng dụng đọc qua Center, kiểm tra kết nối và phạm vi đồng bộ tại Edge. Cho phép chuyển tiếp đúng nguồn cho Center đã ghép cặp. Việc nhìn thấy tín hiệu ở giao diện nội bộ chưa đủ để chia sẻ cho bên thứ ba. Quyền xem kết quả Model cũng không mặc nhiên cấp quyền xem từng đầu vào.
3. Tạo ứng dụng trong **Applications** trên máy phục vụ, chọn quyền và các đối tượng cần dùng. Để đọc giá trị hiện tại cần `values.read`. Chỉ thêm `history.read` cho đối tượng cần tra cứu quá khứ. Đặt thời điểm hết hạn. Chép khóa một lần vào kho bí mật của ứng dụng.
4. Thử với đúng danh tính ứng dụng. Dùng HTTPS có chứng chỉ được tin cậy. Chỉ gửi khóa qua header `Authorization: Bearer …`. Tránh chép khóa vào URL, ảnh chụp, mã frontend, log và nội dung báo lỗi. Phiên đăng nhập quản trị dùng riêng cho Web Console.
5. Sau khi đổi khóa, kiểm tra ứng dụng mới đọc được, khóa cũ bị từ chối và kết nối dài dùng khóa cũ đã đóng. Khi ngừng tích hợp, thu hồi ứng dụng rồi kiểm tra mọi quyền chuyển tiếp từng cấp riêng tại Edge.

## Chọn giao thức

| Nhu cầu | Thao tác | Điều cần kiểm |
|---|---|---|
| Tra cứu có phân trang | GET `/points`, `/search`, `/models` | Tiếp tục bằng con trỏ máy chủ trả về, giữ nguyên bộ lọc |
| Lấy nhiều giá trị hiện tại | POST `/points/latest` | Đối chiếu ID từng mục, thời gian thu thập, chất lượng và khả năng sử dụng |
| Xem lịch sử | GET `/points/{point_id}/history/availability`, POST `/history/query` hoặc `/history/aggregate` | Kiểm tra mode và ranh giới thời gian trước khi tính |
| Theo dõi thay đổi | WSS `/stream` | Đọc snapshot trước delta. Sau khi kết nối lại, đăng ký lại và nhận snapshot mới |
| Xem sự cố | GET `/alarms/active`, `/alarms/history` | Đối chiếu máy nguồn và incident. ACK tại nơi sở hữu sự cố |
| Chuyển dữ liệu theo lịch hoặc sự kiện | **Outputs** | Thử với đích được phép, theo dõi kết quả trong **Delivery Monitor** |

Các đường dẫn trên dùng tiền tố `/api/integration/v1`. Bắt đầu với GET `/info`, `/capabilities` và `/openapi.json` để đọc hợp đồng của máy đang kết nối. Với WSS, gửi header xác thực khi bắt tay. Ví dụ khung đăng ký dưới đây dùng mã minh họa, cần thay bằng ID có quyền.

```json
{"action":"subscribe","request_id":"line-a","point_ids":["00000000-0000-4000-8000-000000000001"],"min_interval_ms":1000}
```

Một bản tin Live có thể đại diện cho nhiều lần đọc. Dùng lịch sử để kiểm tra đầy đủ các thời điểm đã lưu. Thiếu dữ liệu hoặc thiếu căn cứ so sánh đồng hồ có thể làm tuổi dữ liệu không xác định. Đừng biến giá trị đó thành 0 hoặc dùng thời gian nhận gói thay cho thời gian đo.

## Cấu hình phía nhận

- **MQTT qua TLS** mặc định dùng QoS 1 và luôn tắt retain. PUBACK xác nhận broker đã nhận. Kiểm tra thêm bằng subscriber và chống xử lý trùng tại nơi tiêu thụ. Khi gửi Latest, có thể chọn QoS 0. Trạng thái BEST_EFFORT chỉ xác nhận gửi cục bộ, không có PUBACK. Lần gửi lỗi hoặc mất xác nhận không được tự thử lại hay phát lại thủ công.
- **Ngưỡng thay đổi** áp dụng cho cả MQTT và webhook khi chọn gửi theo thay đổi. Với ngưỡng 2 °C, mẫu 82 °C sau lần gửi thành công 80 °C chưa vượt ngưỡng. Mẫu 83 °C được gửi. Thay đổi chất lượng, độ mới, kiểu giá trị và đơn vị vẫn kích hoạt gửi ngay ở kỳ lấy mẫu tiếp theo.
- **Webhook HTTPS** gửi JSON. Dùng khóa riêng của đích và so sánh chữ ký theo thời gian hằng. Chuỗi ký gồm byte ASCII của `X-Factorix-Timestamp`, một byte dấu chấm và nguyên văn body. Tính HMAC-SHA256 với khóa UTF-8, đối chiếu `X-Factorix-Signature` dạng `v1=<hex>` trước khi giải mã JSON. Áp dụng cửa sổ thời gian phù hợp và lưu ID sự kiện đã xử lý. Ghi riêng ID lần giao và ID lần thử để đối soát.
- **Đổi khóa webhook** khi đích ở trạng thái DRAFT hoặc PAUSED và không có lần gửi đang chạy hay bản tin thử đang chờ. Quản trị viên gửi POST /api/v1/integrations/outputs/{output_id}/rotate-secret với JSON chứa revision hiện tại. Ghi nhận webhook_secret ngay khi nhận phản hồi, thay khóa cũ tại bên nhận rồi thử lại trước khi bật đích. Khóa cũ phải bị từ chối. Báo cáo và cảnh báo còn đủ điều kiện tiếp tục dùng cùng ID sự kiện và khóa mới.
- Chỉ trả 2xx sau khi đã tiếp nhận an toàn. 408, 429 và 5xx có thể được gửi lại. Ví dụ, khi hệ thống bận, trả 429 kèm `Retry-After` tính bằng giây. Giữ nguyên khóa chống trùng dù số lần thử thay đổi.
- Nếu gặp 401, kiểm tra máy, khóa, hạn và trạng thái ứng dụng. Với 403 hoặc 404, kiểm tra cả quyền ứng dụng và phạm vi của Edge. Với 413, chia nhỏ lô hoặc khoảng lịch sử. Với 429 hoặc 503, giảm song song và lùi thời điểm thử lại. Giữ ID yêu cầu và thời gian UTC để đối soát.

## Đối soát báo cáo

Mở **Reports → Report Library**, chọn mẫu và kiểm tra nguồn. Chọn máy phát sinh để giới hạn nhật ký, kể cả khi báo cáo được tạo tại Center. Nguồn chỉ có Latest không cung cấp bằng chứng về một ca đã qua. Chọn khoảng đã kết thúc, gồm đầu và loại trừ cuối. **Preview** giới hạn số dòng. Sau khi lưu, ghi lại phiên bản mẫu rồi chọn **Generate**.

Trong **Generated Reports → Details**, đối chiếu ID tác vụ, phiên bản kết quả và phiên bản mẫu riêng biệt. Kết quả v1 có thể dùng mẫu phiên bản 2. Kiểm tra khoảng thiếu và cảnh báo trên bản PARTIAL trước khi dùng số liệu. Đối chiếu mã SHA-256 sau khi tải. Khi quyền nguồn thay đổi, bản đã tạo có thể không còn truy cập được. Tạo bản mới sau khi dữ liệu muộn đã về để giữ nguyên bản đối soát cũ.
