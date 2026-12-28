# Hoàn tất bàn giao nền tảng công nghiệp

## Điều kiện để báo 100%

Phạm vi do chủ dự án xác nhận, cập nhật theo yêu cầu mới nhất. Ghi lại mục tiêu, tiêu chí kiểm chứng, các đích, cách bàn giao, giới hạn thử nghiệm và phần chủ dự án tự làm. Tách thay đổi phát sinh thành mục có bằng chứng. Chỉ loại một mục đã cam kết khi chủ dự án thay đổi phạm vi. Không thu hẹp tiêu chí sau khi thử để hợp thức hóa kết quả.

- Mỗi mục trong phạm vi phải có kết quả đạt, bằng chứng đọc được và giới hạn đã công bố. Mục chỉ khảo sát hoặc thí điểm phải ghi rõ điều cần chứng minh. Tách sửa mã, kiểm riêng, kiểm tích hợp, kiểm trên đích và nghiệm thu của chủ dự án. Không tính việc chưa chạy, bị chặn, bỏ qua hoặc đạt một phần vào tỷ lệ hoàn tất.
- Khi công việc gồm triển khai, kiểm từng cài đặt theo danh sách đã chọn. So mã Git đầy đủ giữa nguồn, bản dựng, image đang chạy và phản hồi của ứng dụng. So cả định danh image thực tế, vai trò, schema và chế độ quản lý. Kiểm health, kết nối hợp lệ, ghi và đọc dữ liệu đúng phạm vi, hàng chờ, đồng bộ, lịch sử và thao tác người dùng liên quan. Chỉ chuyển máy sau khi máy trước đã ổn định. Nếu kiểm thất bại, sửa và kiểm lại hoặc khôi phục bản ổn định gần nhất nếu an toàn. Không kết thúc khi dịch vụ đang dừng, bị treo, thử lại vô hạn hoặc âm thầm mất dữ liệu.
- Chỉ push khi được phép và toàn bộ phần việc của ứng viên đã đạt. Nếu có tích hợp Git, kiểm đúng HEAD của nhánh, CI bắt buộc xanh, merge đúng nhánh đích, xác minh CI sau merge, đồng bộ lại checkout. Nếu SHA merge khác, xác minh cây nguồn, dựng và triển khai lại đúng SHA khi có yêu cầu đồng bộ hệ chạy. Nếu nội dung thay đổi, chạy lại ca bị ảnh hưởng và kiểm tích hợp. Không dùng kết quả cũ thay cho bản mới.
- Chỉ phát hành, ký, đóng gói hay cập nhật OTA khi nằm trong phạm vi. Nếu có, đối chiếu mã nguồn, phiên bản, checksum, chữ ký, bộ cài, Agent và đường nâng cấp người dùng. Khi chủ dự án tách phần này, ghi rõ phiên bản đã phát hành, mã chạy trực tiếp và cách trở lại chế độ quản lý. Không gán trạng thái đã phát hành cho bản chạy thử.
- Bàn giao kèm SHA, tình trạng Git và từng đích, liên kết CI, cách dựng và tái kiểm, số liệu trước/sau, dữ liệu đã dọn, phương án quay lại và rủi ro còn lại. Dừng vì giới hạn tài nguyên thì ưu tiên khôi phục hoạt động. Báo rõ phần dở dang và nguyên nhân. Xem [quyền quyết định](governance.md).

## Mọi miền công nghiệp có cùng vị thế

Mã chạy, SQL, mặc định, hợp đồng, dữ liệu khởi tạo, giao diện, ví dụ, bản dịch, script, công cụ, kiểm thử và tài liệu phải hoạt động độc lập với khách hàng, ngành, sơ đồ, tên, địa chỉ và số lượng máy của một môi trường mẫu. Không rẽ nhánh theo mã tài sản, nhãn Edge, UUID khách hàng, thứ tự bản ghi hay hậu tố tên. Lấy danh tính từ hợp đồng, chọn phạm vi theo quyền, dùng topology và cấu hình của người vận hành. Tách các bộ mô phỏng cụ thể cùng tệp, ảnh và số liệu đo riêng ra khỏi mã sản phẩm.

Dùng tài sản tổng hợp tối thiểu để kiểm một quy tắc cụ thể. Biến đổi tên, kiểu dữ liệu, đơn vị, tổ chức cây, nguồn, ngôn ngữ và số lượng theo ca. Kiểm trạng thái rỗng, một nguồn, nhiều nguồn với mã trùng, thay thứ tự, nguồn biến mất và vượt giới hạn. Mọi giới hạn có căn cứ về nghiệp vụ, tài nguyên hoặc hợp đồng phải được giải thích. Giữ ID, tương thích dữ liệu cũ và phạm vi phân quyền khi tổng quát hóa. Không sửa lịch sử migration đã áp dụng. Có thể cung cấp mẫu tùy chọn theo loại thiết bị có thể tái sử dụng. Mẫu không gán sẵn địa chỉ, gửi lệnh hay chọn dữ liệu người dùng.

## Mã sạch và tài liệu đồng bộ

- Kiểm tra diff và từng tệp có chủ đích. Bỏ mã chết, trùng lặp, nhánh debug, cấu hình riêng cho lần thử, đường dẫn cục bộ trong sản phẩm. Không để dữ liệu tạm, cache, log, file tải xuống, khóa, bản sao cơ sở dữ liệu hay gói build lẫn trong nguồn. Dùng thư mục ngoài checkout cho bằng chứng và thư mục làm việc tạm. Bảo toàn tệp người dùng, fixture kiểm thử có chủ đích và tài nguyên cần để quay lại. Không dọn toàn máy.
- Mỗi thay đổi có đối chiếu tác động tới kiến trúc, vòng đời, dữ liệu, giao thức, quyền, logic, xử lý lỗi, luồng người dùng, bảo trì và phương án phục hồi. Cập nhật README, wiki, tài liệu kỹ thuật, hợp đồng, ADR, Harness, đồ thị và bài kiểm tương ứng. Với phần không bị ảnh hưởng, ghi lý do. Giữ mốc lịch sử tách khỏi mô tả hiện hành. Xem [chủ sở hữu tài liệu](documentation.md).
- Thử nhanh theo thay đổi. Khi chốt mã, chạy nền các nhóm độc lập trên snapshot cố định. Ghi thời hạn, dữ liệu đầu vào, tiêu chí dừng, lỗi và log riêng. Không dùng hai bài ghi chung một bộ dữ liệu. Không suy rộng thử đồng hồ mô phỏng thành chạy bền theo thời gian thật.

## Kiểm tra trải nghiệm như người vận hành

- So ảnh và bước thao tác cũ với bản thực chạy. Chỉ dùng ảnh để tái hiện và tham chiếu, xác minh lại trước khi kết luận. Kiểm ở màn hình rộng, máy tính xách tay và vùng hiển thị hẹp. Ghi kích thước và phạm vi đã kiểm. Trả lại kích thước ban đầu, không thay đổi tuỳ chọn hoặc để lại bản nháp, dữ liệu thử.
- Kiểm từ trang chưa có dữ liệu qua thao tác đầu tiên đến trạng thái có dữ liệu. Phân biệt đang tải, lỗi, trống, không khớp bộ lọc, thiếu quyền, thiếu nguồn và mất kết nối. Đặt hướng dẫn cạnh điều khiển tương ứng, chỉ dẫn hành động đúng quyền. Tên, giá trị dài và đơn vị phải đọc được. Cột, khoảng cách và thứ tự tab phải theo luồng công việc. Không đẩy hướng dẫn vào giữa khoảng trống lớn hay bắt cuộn bảng trống.
- Kiểm văn bản hiển thị, trợ năng, tiêu điểm, mức tương phản, thông báo lỗi và đường sửa. Bỏ dấu vết nội bộ, viết tắt không rõ, nút giả và tên kỹ thuật không cần thiết. Giữ mã đối soát cần thiết trong chi tiết. Kiểm các nút bằng cả chuột và bàn phím theo phạm vi thay đổi. Không tự đánh dấu tính năng sắp ra mắt là đã có.

## Kiểm đối chiếu tự động

Chạy ở checkout sạch. Lưu cả hai tệp ngoài repo. Dùng cùng một danh sách đã duyệt trong suốt hai bước. Khóa phạm vi bằng bản đối chiếu riêng và rà lại nếu có thay đổi.

```sh
python3 -B -m harness handoff-check --phase candidate --scope "$H/scope.json" --results "$H/candidate.json"
python3 -B -m harness handoff-check --phase final --scope "$H/scope.json" --results "$H/final.json"
```

- `scope.json` gồm mảng ID duy nhất `items`, mảng `targets` (rỗng nếu không triển khai), cờ boolean `merge`. Từng đích là một cài đặt. Không ghi mật khẩu hay chuỗi kết nối.
- Tệp kết quả ghi `revision` đủ 40 ký tự. `items`, `targets`, `review` là bảng theo ID. Mỗi dòng có `status` bằng `PASS` và `evidence` là đường dẫn tương đối đến tệp chứng cứ bên dưới thư mục kết quả. Bảng review gồm `general`, `architecture`, `contracts`, `flows`, `docs`, `regression`, `cleanup`. Ghi cơ sở của từng kết luận trong tệp dẫn chiếu.
- Với từng ID trong `items`, ghi riêng `assessment` và `reason` đối chiếu đủ tiêu chí gốc. Bước kiểm riêng có thể thành công khi tiêu chí tổng thể còn thiếu. Nếu chưa đủ bằng chứng, giữ `assessment` là `PARTIAL` hoặc `NOT_RUN`. Lệnh sẽ chặn cả hai giai đoạn nếu thiếu lý do hoặc kết luận chưa đạt. Hồ sơ cũ chỉ có trạng thái kiểm riêng phải đối chiếu lại trước khi dùng.
- Nếu có ma trận tiêu chí ngoài Git, ghi đường dẫn tương đối `criteria` dưới thư mục của scope cùng `criteria_sha256` trong scope. Ghi cùng mã SHA-256 trong kết quả. Chỉ thay đổi căn cứ khi chủ dự án đã duyệt, lưu hồ sơ cả hai lần. Lệnh kiểm tra tệp gốc có thay đổi và các kết luận có đủ, người nghiệm thu phải kiểm nội dung.
- Mỗi đích cần thêm SHA `built`, `running`, `served`, định danh đầy đủ `image` và `running_image`, kết quả `health`, `data_flow`, `browser`. Nếu chọn merge, bước final cần `integration` có SHA `candidate`, `merged`, `synced` và hai bản ghi `premerge`, `postmerge` có status, evidence, commit, conclusion.
- Lệnh chỉ đối chiếu tính nhất quán của khai báo với Git tại chỗ và sự tồn tại của tệp. Người kiểm tra phải đọc log, đối chiếu Git từ xa, CI, nguồn, quyền và đích thật. Kết quả không tự cấp quyền, không cập nhật hệ thống và không thay thế nghiệm thu nghiệp vụ.
