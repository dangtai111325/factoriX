# FactoriX IIoT Platform

FactoriX thu thập dữ liệu thiết bị tại nhà máy, gắn tín hiệu với cây tài sản ISA-95 và hiển thị trạng thái, lịch sử, cảnh báo và báo cáo trên Web Console. Mỗi **Edge** thu thập từ các nguồn tại chỗ. **Center** tổng hợp dữ liệu được phép chia sẻ từ nhiều Edge để so sánh các nhà máy trên cùng dashboard.

[Trang FactoriX](https://dangtai111325.github.io/factoriX/) · [Tải bản mới nhất](https://github.com/dangtai111325/factoriX/releases/latest) · [Hướng dẫn sử dụng](wiki/README.md) · [Lịch sử phát hành](https://github.com/dangtai111325/factoriX/releases)

## Mã nguồn hiện hành

Khi khởi động hoặc nhận lại khóa, tiến trình thu thập trên Edge mặc định chờ 5 giây rồi kiểm lại quyền đọc. Xem [điều kiện chuyển quyền](docs/industrial-runtime.md#chuyển-quyền-thu-thập) trước khi dùng nhiều tiến trình dự phòng.

Xem [kiến trúc, dữ liệu và điều kiện tương thích](docs/industrial-runtime.md) cùng [bảng tra biểu đồ](docs/dashboard-chart-reference.md) để hiểu cách hệ thống xử lý dữ liệu thiếu, quyền và khôi phục.

- [Data Model](wiki/data-models.md) cho phép xem dữ liệu, kiểm kiểu và đánh giá ánh xạ trước khi nhân bản. [Dashboard Studio](wiki/thao-tac-web-console.md#tìm-và-dùng-ký-hiệu-trong-studio) có bảng lưới và canvas giám sát. Chọn nguồn theo quyền và cấu hình từng nơi.
- [Output](wiki/outputs.md) có mẫu JSON dùng tại chỗ. Đối chiếu [hợp đồng v1](docs/output-v1.md) trước khi kết nối bên nhận qua HTTPS hoặc MQTT.
- [Đối soát dữ liệu gửi ra](wiki/tich-hop-du-lieu.md) giải thích số mẫu được dùng trong một khoảng và cách tra lỗi khi đích đã bị thu hồi. [Kiểm tra trước khi quay về LEGACY](docs/legacy-preflight.md) liệt kê liên kết có nguy cơ không tương thích.
- [Tiêu chí bàn giao](harness/rules/industrial-delivery.md) áp dụng cho từng thay đổi. Phiên bản ứng dụng đang chạy, mã Git và bộ cài đã phát hành được xác minh riêng. Các tính năng mô tả ở nhánh này có thể chưa có trong gói tải xuống.

## Tải bộ cài · Demo Preview

Bản **1.1.2** dành cho đánh giá trên Windows và Linux x64. Đối chiếu phiên bản, commit và SHA-256 trên trang phát hành của gói bạn chọn.

1. Chuẩn bị Docker Desktop ở chế độ Linux containers trên Windows hoặc Docker Engine và Compose v2 trên Linux. Cần Internet để tải ba image phụ thuộc chính thức.
2. Trong **Assets**, tải ZIP có đuôi `-windows-x64.zip` hoặc `-linux-x64.zip` và tệp `.zip.sha256` cùng tên. Kiểm tra checksum rồi giải nén toàn bộ gói. Giữ ZIP gốc để sửa hoặc tiếp tục cài đặt.
3. Chạy `Setup-Windows.exe` hoặc `bash setup-linux.sh`. Xem kế hoạch cài đặt, xác nhận rồi chọn **Continue setup** trong Setup hoặc FactoriX Manager.
4. Chọn **Edge** hoặc **Center**, tạo tài khoản Administrator và đăng nhập tại URL do trình cài đặt cung cấp. Hệ thống mới chưa có dữ liệu nhà máy.

[Xác minh checksum, cài đặt và truy cập từ Linux không có desktop](wiki/README.md#online-install) · [Vận hành bằng Manager](wiki/README.md#10-manager-vận-hành-dung-lượng-và-gỡ-cài-đặt)

## Cập nhật từ 1.1.0 hoặc 1.1.1 lên 1.1.2

Kênh cập nhật có chữ ký hỗ trợ các bản cài đã đăng ký Agent. Các phiên bản 1.1.0 đến 1.1.2 dùng schema `0040_output_policy`. Agent chỉ thay image ứng dụng khi schema và các phụ thuộc lưu trữ tương thích. Mỗi máy cần Administrator phê duyệt riêng.

Nếu máy đang dùng Agent cũ, đặc biệt khi đã nâng cấp ứng dụng trước đó, hãy nhờ người quản trị máy chủ [cập nhật Agent từ bộ cài 1.1.2](wiki/README.md#agent-maintenance) trước khi cài ứng dụng. Bước này chỉ áp dụng khi kênh đang cung cấp bản mới hơn. Bộ cài mới đã có Agent tương ứng.

1. Đăng nhập trên máy cần cập nhật, mở **Administration → Software Updates** và kiểm tra **Installed version** cùng commit.
2. Chọn **Check for updates**. Đọc ghi chú phát hành và xác nhận phiên bản đích là **1.1.2**.
3. Khi được phép tạm ngừng Web Console và thu thập dữ liệu, chọn **Install update** rồi **Confirm downtime and install**. Agent tải image trước khi dừng ứng dụng.
4. Sau khi kết nối lại, kiểm tra phiên bản, tín hiệu, lịch sử và tình trạng liên kết Edge–Center trước khi chuyển sang máy tiếp theo.

Bản 1.0.0 khác schema nên không thể cập nhật trực tiếp theo cách này. Nếu Agent ngoại tuyến, kiểm tra FactoriX Manager trên máy chủ. [Xử lý lỗi và kiểm tra sau cập nhật](wiki/README.md#software-updates)

## Bắt đầu với dữ liệu nhà máy

- [Tạo cây tài sản, thêm kết nối và đọc tín hiệu đầu tiên](wiki/README.md#0-quickstart-từ-hệ-thống-trống). Dùng **View in graph** để định vị tín hiệu trên **Knowledge Graph**.
- [Chọn giao thức và kiểm tra địa chỉ thiết bị](wiki/README.md#3-kết-nối-và-tín-hiệu). Xem mẫu đọc cho Modbus, OPC UA, MQTT, HTTP, WebSocket và các nguồn khác.
- [Ghép các Edge với một Center](wiki/van-hanh-edge-center.md). Kiểm tra fingerprint, giới hạn dữ liệu chia sẻ và xác minh nguồn trên dashboard.
- [Thao tác trên Web Console](wiki/thao-tac-web-console.md) và [tích hợp dữ liệu, chuyển sự kiện, đối soát báo cáo](wiki/tich-hop-du-lieu.md).

## Kiến trúc và vận hành

### 2. Kiến trúc triển khai

Mỗi bản cài có một Docker Compose project riêng gồm ứng dụng, PostgreSQL, RabbitMQ và TDengine. Trong container ứng dụng, Web Console và API dùng HTTP `8080`, còn kết nối giữa các máy dùng TLS `8443`. Cổng trên máy chủ tùy kế hoạch cài đặt.

Vai trò lưu trong `installation_profile`. Edge chạy các worker thu thập và ghi nhận khi cấu hình broker và lưu trữ hợp lệ. Center nhận dữ liệu từ Edge và không chạy worker thu thập OT tại chỗ.

### Luồng dữ liệu từ Edge đến Center

Edge đọc thiết bị, đưa quan sát qua RabbitMQ và ghi lịch sử vào TDengine. Worker kiểm tra epoch của tín hiệu, nhận diện mẫu trùng bằng `event_uid` và xác nhận với RabbitMQ sau khi ghi thành công. Khi mất kết nối tới broker, Edge lưu mẫu vào spool để phát lại. Center nhận dữ liệu qua kênh đồng bộ riêng theo chính sách chia sẻ. [Hợp đồng dữ liệu và kiến trúc](docs/README.md)

Trên Center, **Last history write** trên thẻ Edge giúp phân biệt việc ghi lịch sử với trạng thái kết nối. Xem [hướng dẫn đối chiếu đồng bộ](wiki/README.md#đồng-bộ-trực-tiếp-lịch-sử-và-backfill) và [cách xử lý sự kiện MQTT phát lại](docs/README.md#mqtt-structured-event-receipts).

### 5. Data Models v2

Model kết hợp tín hiệu và quy tắc tính toán thành các trường có nghĩa cho vận hành. Engine giải quyết truy vấn lịch sử `value_at` theo từng vòng và giới hạn bộ nhớ đệm theo tenant và epoch. [Tạo model và kiểm tra quy tắc](wiki/README.md#4-data-models-và-rules)

### 6. Storage & Historian

**Raw** cho phép xem lịch sử quan sát. **Stored** hiển thị dữ liệu được ghi theo chính sách. Với `ON_CHANGE`, thay đổi chất lượng hoặc lý do vẫn tạo bản ghi khi giá trị giữ nguyên. [Cấu hình lưu trữ và xem lịch sử](wiki/README.md#5-storage-và-historian)

Xuất CSV hoặc JSON theo trang với tối đa 100.000 mẫu và 32 MiB mỗi lượt. [Cách tạo, hủy và tải tệp](wiki/README.md#truy-vấn-đối-chiếu-và-xuất-lịch-sử).

### 7. Dashboard Studio

Gán nguồn dữ liệu, xem trước rồi xuất bản dashboard. Các widget dùng chung cơ chế đọc và đăng ký nguồn trong Web Console. [Thiết kế dashboard và kiểm tra bản xuất bản](wiki/README.md#6-dashboard-và-studio)

### 9. Bảo mật

Web Console xác thực phiên bằng cookie. Vai trò tài khoản quyết định quyền thao tác, còn vai trò Edge hoặc Center giới hạn chức năng của bản cài. Cấp quyền riêng cho từng ứng dụng tích hợp. [Quản trị tài khoản và quyền truy cập](wiki/thao-tac-web-console.md#quản-trị-cảnh-báo-và-báo-cáo)

## Phát triển và phát hành

- [Mã nguồn](apps/README.md) · [Hạ tầng](infrastructure/README.md) · [Kiểm thử](tests/README.md) · [CI](.github/workflows/ci.yml)
- [Harness](harness/START_HERE.md) · [Nghiệm thu Edge–Center](harness/runbooks/edge-center-acceptance.md) · [Quy trình đóng gói](harness/runbooks/installer-release.md) · [Phát hành OTA](harness/runbooks/ota-release.md)
- [Các hạng mục cần hoàn thành trước khi thương mại hóa](COMMERCIALIZATION_BACKLOG.md)
