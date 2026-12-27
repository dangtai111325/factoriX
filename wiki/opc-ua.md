# Kết nối OPC UA có chứng thư ứng dụng

Chọn **Connections → New connection → OPC UA** trên Edge. Mặc định dùng **SignAndEncrypt** và **Basic256Sha256**. Hai ứng dụng xác thực bằng chứng thư, còn danh tính người dùng trong phiên là **Anonymous**. Nhờ quản trị viên máy chủ chỉ cấp quyền đọc và duyệt các node cần thiết. Nếu thiết bị chỉ hỗ trợ chứng thư do CA cấp, chính sách khác hoặc bắt buộc tài khoản người dùng trong phiên mã hóa, cấu hình này chưa đáp ứng được. Hãy kiểm tra với quản trị viên thiết bị trước khi triển khai.

## Chuẩn bị

| Tệp | Lấy từ đâu | Kiểm tra |
| --- | --- | --- |
| **Client application certificate** | Chứng thư công khai của ứng dụng đọc trên Edge | Có mục đích `clientAuth`. Quản trị viên OPC UA cần thêm chứng thư này vào danh sách tin cậy của máy chủ. |
| **Trusted server certificate** | Chứng thư công khai của ứng dụng máy chủ do quản trị viên thiết bị cung cấp | Có mục đích `serverAuth`. Địa chỉ IP hoặc tên DNS trong Subject Alternative Name phải khớp với host của Endpoint. |
| **Client private key** | Khóa bí mật tương ứng với chứng thư ứng dụng đọc | PKCS#8 không mã hóa, định dạng DER. Chỉ nhập trong phiên quản trị được bảo vệ. Không gửi cho máy chủ OPC UA, người hỗ trợ hay qua chat. Không nhập khóa bí mật của máy chủ vào Edge. |

Mỗi tệp là DER nhị phân, tối đa 8.000 byte. Đổi tên tệp PEM sang `.der` không đổi định dạng. Hai chứng thư tự ký dùng hai cặp khóa RSA riêng biệt từ 2.048 đến 4.096 bit, chữ ký SHA-256, còn hiệu lực, mỗi chứng thư có đúng một URI ứng dụng trong Subject Alternative Name. Kiểm tra các mục đích sử dụng khóa `digitalSignature`, `keyEncipherment`, `dataEncipherment` và mục đích riêng trong bảng. Đối chiếu đồng hồ Edge và máy chủ.

Dùng HTTPS với máy chủ quản trị đã xác minh. Trình duyệt có thể cho phép Web Crypto khi trang HTTP ở `localhost` hoặc tên con phân giải về máy cục bộ. Điều này không bảo đảm các chặng tiếp theo của proxy đã mã hóa. Kiểm tra toàn bộ đường truyền trước khi nhập khóa. [W3C Secure Contexts, mục 3.1 và 5.2](https://www.w3.org/TR/secure-contexts/#is-origin-trustworthy).

## Đối chiếu và chạy thử

1. Điền Endpoint đầy đủ, ví dụ `opc.tcp://server.example.invalid:4840/line/`. Thay host và đường dẫn bằng giá trị do quản trị viên thiết bị cấp. Nếu danh sách cho phép đang áp dụng, kiểm tra host và cổng được cấp quyền trên Edge. Không ghép tài khoản hoặc mật khẩu vào URL.
2. Chọn hai chứng thư công khai. Xem **Selected server SHA-256** và **Selected client SHA-256**. Khi thay chứng thư, các dòng **Stored** là bộ đang lưu. Qua kênh độc lập đã xác minh, nhờ quản trị viên đối chiếu cả 64 ký tự của từng dấu vân tay với chứng thư trên máy chủ và chứng thư máy chủ đã tin cậy. Lệnh sau đọc chứng thư công khai và tính SHA-256 của toàn bộ DER. [Tài liệu OpenSSL x509](https://docs.openssl.org/3.5/man1/openssl-x509/).

   ~~~sh
   openssl x509 -inform DER -in server.der -noout -fingerprint -sha256
   openssl x509 -inform DER -in client.der -noout -fingerprint -sha256
   ~~~

   Khi so sánh, bỏ dấu hai chấm và bỏ qua khác biệt chữ hoa, chữ thường. Nếu có một ký tự khác, dừng lại và xác minh nguồn tệp. Dấu vân tay tính từ một tệp tải về chỉ nhận diện tệp đó. Quyết định tin cậy cần dựa trên xác nhận của quản trị viên. [OPC UA Part 4, mục 6.1.3](https://reference.opcfoundation.org/specs/OPC-10000-4/6.1.3).
3. Chọn khóa bí mật của client, xác nhận sau khi cả hai dấu vân tay đều khớp và máy chủ đã tin cậy client. Nếu thay tệp hoặc đổi Endpoint, kiểm tra lại trước khi xác nhận. Giao diện kiểm dấu vân tay cục bộ. Máy chủ FactoriX kiểm định dạng, chữ ký, cặp khóa, hạn và host khi lưu.
4. Chọn **Save & test**. Cấu hình được lưu trước khi thử kết nối. Nếu thử thất bại, mở lại kết nối để sửa và thử tiếp. Với thiết bị chỉ đưa chứng thư chưa biết vào danh sách từ chối sau lần kết nối đầu, hãy nhờ quản trị viên nạp thủ công chứng thư công khai của client trước khi xác nhận.
5. Khi kiểm tra thành công, dùng **Add data** để duyệt và chọn Node ID, kiểm giá trị và chất lượng của một tín hiệu đã biết. Thử cả trường hợp giá trị thay đổi nếu dùng subscription. Kết nối thành công chưa chứng minh người dùng có quyền đọc mọi node.

## Khi báo lỗi hoặc sắp hết hạn

- **BadCertificateUntrusted** thường xuất hiện khi máy chủ chưa chấp thuận đúng chứng thư của client. Kiểm tra đúng máy chủ và dấu vân tay trong danh sách tin cậy. Không bật tự động chấp nhận.
- **Server certificate is not trusted**, lỗi URI hoặc host yêu cầu đối chiếu chứng thư hiện tại, URI ứng dụng công bố và Endpoint. Khi máy chủ đổi chứng thư, cả tên máy và khóa công khai đều có thể giữ nguyên trong khi dấu vân tay đã đổi.
- **Expired** hoặc **not yet valid** yêu cầu kiểm đồng hồ và hạn của cả hai chứng thư. Giao diện cảnh báo khi thời hạn gần nhất còn tối đa 30 ngày. Khi hết hạn, kết nối cần bộ chứng thư hợp lệ trước khi nhận dữ liệu tiếp.
- **Timeout** hoặc **Network** cần kiểm DNS, cổng, tường lửa và nhật ký máy chủ theo thời điểm thử. Một số thiết bị đóng kết nối trước khi trả mã lỗi chứng thư.
- **None** chỉ dùng khi thử nghiệm trên mạng cách ly với xác nhận riêng. Không hạ cấp một kết nối đang được bảo vệ để xử lý lỗi. Không gửi tài khoản vận hành qua chế độ này.

Khi đổi chứng thư, chuẩn bị trước thời gian bảo trì và phương án phục hồi cấu hình hợp lệ. Nếu không thay bộ chứng thư, giữ trống cả ba tệp khi chỉnh thông tin khác trên cùng host. Nếu thay, nạp lại cả ba tệp, xác nhận và thử lại. Sau khi kiểm cả dữ liệu thực và trạng thái thu thập, nhờ quản trị viên thu hồi quyền tin cậy của chứng thư cũ theo quy trình tại chỗ.
