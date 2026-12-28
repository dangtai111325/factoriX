# Tạo, kiểm tra và tái sử dụng Data Model

Một Data Model tập hợp những giá trị mới nhất từ một hoặc nhiều máy thành nội dung JSON gọi là **body**. Bạn đặt tên trường, chọn nguồn, quy định kiểu dữ liệu và viết công thức. Dashboard hoặc ứng dụng được cấp quyền có thể dùng các trường đó. Muốn gửi bản tin sang MES, hãy cấu hình riêng [Integrations → Outputs](outputs.md).

## Lần đầu mở Data Models

Khi danh sách trống, người có quyền tạo thấy **Create model** và hướng dẫn ba bước. Nếu đã có mô hình nhưng tìm kiếm không cho kết quả, bấm **Clear** trước khi tạo mới. Tài khoản chỉ đọc cần người có quyền tạo giúp.

1. **Basics** đặt tên, mô tả và chu kỳ đọc. Nếu tên hoặc chu kỳ chưa hợp lệ, chọn **Next: Body** để chuyển về ô đầu tiên cần sửa. Nếu tên vừa được sử dụng trong lúc bạn soạn, bước lưu sẽ đưa bạn về ô tên và giữ bản nháp. Trên màn hình rộng, thiết lập chu kỳ nằm cạnh phần tên. Màn hình nhỏ xếp chúng theo thứ tự dọc. Đọc nhanh hơn tín hiệu đầu vào có thể lặp giá trị. Đọc chậm hơn có thể bỏ qua biến động ngắn.
2. **Body** chọn hoặc kéo tín hiệu, dùng **Map all** khi cần nhiều trường. Có thể dùng **Paste JSON** để tạo cấu trúc trước, sau đó nối nguồn. Khi có trường, mở **Keyboard shortcuts** để xem phím tắt.
3. **Review** kiểm tra giá trị, nguồn và phép tính. Dùng **Save paused** để lưu mà chưa chạy. Nút **Save & run** phụ thuộc quyền vận hành. Kiểm dữ liệu thực trước khi dùng cho báo cáo hoặc gửi ra ngoài.

## Tạo mẫu cho một máy

Giả sử máy DV-407 có công suất theo kW và tín hiệu đang chạy. Mục tiêu là có mẫu như sau, trong đó công suất bằng 0 và máy dừng đều là giá trị hợp lệ.

```json
{
  "power_kw": 0.0,
  "running": false
}
```

1. Mở **Data Models → Create model**. Ở **Basics**, đặt tên dễ phân biệt theo dây chuyền và mã máy. Chọn **Sampling rate** là 1 giây để bắt đầu. Với mô hình thông thường, mức tùy chỉnh từ 0,2 đến 3.600 giây. Đây là chu kỳ tính mô hình. Muốn đổi chu kỳ đọc PLC, hãy sửa công việc thu thập ở kết nối nguồn.
2. Bấm **Next: Body**. Trong cây dữ liệu, thử tìm `DV407`, `DV-407` hoặc `DV 407`. Khi nhiều nhà máy dùng cùng mã, hãy xem đường dẫn đầy đủ. Nếu cây không có tín hiệu cần thiết, kiểm tra kết nối và trường đã gắn với tài sản trước khi tạo mô hình.
3. Chọn **Field**, đặt khóa `power_kw`, gắn tín hiệu công suất và chọn kiểu `float`. Lặp lại với `running` và kiểu `bool`. Hãy kiểm tra đơn vị tín hiệu. Đặt tên `power_kw` cho một nguồn đo bằng W sẽ không tự đổi W sang kW.
4. Nếu nguồn đo bằng W, dùng **Rule** thay cho ánh xạ trực tiếp. Gõ `$` để chọn tín hiệu từ gợi ý rồi chia cho `1000`. Ví dụ `$machine[DV-407].power_w / 1000` chỉ áp dụng nếu máy và khóa trên hệ thống của bạn trùng ví dụ. Chọn kiểu `float`, đối chiếu 2.500 W phải ra 2,5 kW. Xem thêm [bảng hàm của Rule Editor](README.md#4-data-models-và-rules).
5. Mở **Live preview → Fields**, tìm `power_kw` và đối chiếu đường dẫn, loại dữ liệu, đơn vị nguồn và kết quả. Chọn một dòng để quay lại trường cần sửa, kể cả khi trường nằm trong nhánh đang thu gọn.
6. Bấm **Next: Review**, kiểm lại các luật và chu kỳ. Chọn **Save paused** nếu còn nghi ngờ về nguồn. Khi đã kiểm xong, chọn **Resume** ở danh sách hoặc **Save & run** ở bước Review nếu tài khoản được vận hành. Mở **Live body** và kiểm ít nhất hai lần lấy mẫu, cả thời điểm và giá trị. **Cancel** cho phép bỏ thay đổi chưa lưu sau khi xác nhận.

Nếu dùng **Paste JSON**, bản mẫu tạo khung trường. Bạn vẫn cần gắn từng nguồn hoặc công thức. Dùng **Object** cho nhóm có tên và **Array** cho các phần tử theo vị trí. Trong mô hình thông thường, mỗi khóa dài tối đa 128 ký tự, tối đa 16 mức và 2.000 trường. Không đặt hai khóa trùng nhau trong cùng object.

## Đọc chất lượng và kiểu đầu ra

**Live preview** tính bản nháp với dữ liệu thật. Chu kỳ xem trước tối thiểu một giây, ngay cả khi chu kỳ chạy ngắn hơn. Tạm dừng bằng **Pause live preview** để xem một mẫu cố định. Dùng **Evaluate now** để lấy một mẫu khác. Tạm dừng xem trước chỉ ảnh hưởng trình soạn thảo. Dùng **Pause** ở danh sách nếu cần dừng mô hình đang chạy.

| Dấu hiệu trong Fields | Cần kiểm tra |
| --- | --- |
| **Input float64 kW**, **Output int** | Kiểu nguồn là số thực. Chuyển sang số nguyên sẽ bỏ phần lẻ. Nếu cần giữ số lẻ, chọn `float`. **Round digits** nhận từ 0 đến 12 chữ số, làm tròn sau khi ép kiểu. |
| **Output auto**, **JSON integer** | Mẫu hiện tại là số nguyên. Auto có thể đổi kiểu khi thay nguồn hoặc khi luật trả kết quả khác. Đặt kiểu cụ thể nếu hệ đích yêu cầu. |
| **No value**, `null` | Kiểm tra đầu vào, biểu thức và nhánh dự phòng. Đừng đổi thành 0 chỉ để xóa cảnh báo. `0`, `false`, chuỗi rỗng và `null` có ý nghĩa khác nhau. |
| **stale**, **paused**, **missing**, **no data** | Đối chiếu kết nối, thời gian mẫu gần nhất, tài sản và tín hiệu còn hoạt động. Với luật nhiều đầu vào, xem lại từng nguồn, kể cả khi luật đã trả giá trị dự phòng. |
| Lỗi chuyển kiểu hoặc lỗi công thức | Chọn dòng báo lỗi và sửa trong **Body**. Trường không xuất được trả `null` kèm lỗi, trường hợp lệ vẫn giữ giá trị. Một giá trị nguồn tốt chưa đủ để bảo đảm công thức hợp lệ. |
| **Large integer** | Số đếm có thể vượt khoảng chính xác của JavaScript. Với `9007199254740993`, giữ văn bản JSON gốc và dùng trình đọc giữ đủ chữ số, hoặc xuất kiểu `string` nếu bên nhận đồng ý. |

Bật **Show only fields to review** để lọc cảnh báo. **JSON** và **Compact** hiển thị cùng nội dung, khác cách xuống dòng. Khi có lỗi trường, **Copy JSON** bị khóa. Nếu có dữ liệu thiếu hoặc chất lượng chưa đảm bảo, **Copy sample** vẫn chép nội dung hiện tại kèm các giá trị thiếu trong mẫu. Hãy kiểm tra quyền chia sẻ vì bản mẫu có thể chứa số liệu vận hành thật.

## Kiểm tra lược đồ JSON trước khi nối hệ đích

Với mô hình thông thường, mở **Schema** ở **Body** hoặc **Review**, dùng **Copy schema** hoặc **Download schema** để lấy `model-output.schema.json`. Tệp mô tả cấu trúc bản nháp hiện tại. Bạn có thể đối chiếu trước khi lưu. Không có thao tác gửi mạng tới hệ đích khi sao chép hoặc tải tệp.

- Mỗi object có đủ khóa đã định nghĩa và không thêm khóa ngoài danh sách. Một khóa bắt buộc vẫn có thể mang giá trị `null`. Với máy mất kết nối, `{"power_kw":null,"running":false}` có thể đúng cấu trúc trong khi dữ liệu chưa đủ để tính điện năng.
- `int`, `float`, `bool`, `string` ứng với `integer`, `number`, `boolean`, `string`. `timestamp` là chuỗi có định dạng `date-time`. Bật kiểm tra định dạng ở công cụ đích nếu cần kiểm thời gian. `auto` và `json` chấp nhận mọi kiểu JSON.
- Array có số vị trí cố định. Lược đồ mô tả từng vị trí theo `prefixItems`. Kiểm tra lại bên nhận nếu chèn, xóa hoặc đổi thứ tự dòng trong array. Dùng công cụ hỗ trợ [JSON Schema Draft 2020-12](https://json-schema.org/draft/2020-12/json-schema-core#section-10.3).
- Tệp chứa tên trường đầu ra. Tệp không kèm giá trị hiện tại, công thức, ID kết nối hay ID tín hiệu nguồn. Đơn vị và ngưỡng chất lượng cần thỏa thuận riêng. Mô hình tổng hợp nhiều Edge ở chế độ strict có đầu ra riêng do bộ tính tạo nên không hiện tab Schema này.

Trước khi bàn giao, kiểm một mẫu đầy đủ và một mẫu có `null`. Lược đồ phải chấp nhận cả hai, nhưng bên nhận cần xử lý mẫu thiếu theo quy trình của nhà máy. Thử thêm một bản sao ngoại tuyến có `"running":"false"` để xác nhận bên nhận phát hiện chuỗi thay vì boolean. Sau khi đổi tên trường hoặc đổi loại dữ liệu, lấy lại lược đồ và kiểm tra các ứng dụng phụ thuộc. Đối chiếu riêng [quyền đọc từng trường](tich-hop-du-lieu.md) và **Preview payload** của [Outputs](outputs.md) vì bản tin tích hợp còn thông tin bao ngoài và quy tắc kiểu riêng.

## Sao chép để dùng lại

| Mục đích | Thao tác | Cần kiểm trước khi chạy |
| --- | --- | --- |
| Thử công thức trên cùng máy | **Duplicate…** rồi đặt tên bản sao | Bản sao ở trạng thái **Paused**, giữ nguồn cũ và công thức hiện tại. |
| Áp dụng cùng cấu trúc cho máy khác | **Duplicate to resources…**, chọn máy đích rồi đọc kết quả đối chiếu | Xác nhận đúng máy, khóa tín hiệu, kiểu và đơn vị. Mỗi lần chọn tối đa 100 đích. Những nhánh nằm ngoài nguồn được thay vẫn đọc nguồn gốc. |

Mặc định chỉ cho chọn đích có đủ tham chiếu. **All references match** cho biết cấu hình tìm được các tham chiếu tương ứng. Hãy kiểm cả số đo và thời gian mẫu thật. Nếu bỏ bộ lọc đầy đủ và xác nhận sao chép một phần, các trường chưa khớp **vẫn đọc tín hiệu của máy gốc**. Giữ bản sao tạm dừng, gắn lại từng trường và kiểm các luật có nhiều nguồn. Không tổng hợp sản lượng từ cả hai máy trước khi xác minh để tránh cộng trùng.

Nếu nguồn hoặc máy đích thay đổi trong lúc xem trước, tải lại và kiểm kế hoạch mới. Khi thao tác bị ngắt, xem **Results** và tìm theo tên ở **Data Models** trước khi làm lại. Chỉ thực hiện lại cho các máy chưa có bản sao. Với mô hình đang chạy, **Save changes** tác động các lần tính tiếp theo. Nếu cần đối chiếu độc lập, hãy thử trên bản sao đang tạm dừng.

## Tổng hợp công suất và sản lượng từ nhiều Edge

Dùng **Strict multi-Edge summary** tại Center để theo dõi năng lượng tiêu thụ trên một đơn vị sản phẩm. Nếu chỉ cần một nguồn hoặc muốn tự viết công thức, dùng Data Model thông thường. Tạo mô hình tổng hợp riêng để tránh thay đổi các trường mà hệ đích đang dùng.

1. Trong **Basics**, bật **Strict multi-Edge summary**. Quy định cùng đơn vị tốc độ sản xuất cho tất cả nguồn, cùng đơn vị công suất và đơn vị của kết quả chia. Ví dụ, với `units/h` và `kW`, nhập `kWh/unit` cho kết quả. Hệ thống kiểm tra nhãn đơn vị của tín hiệu, không tự quy đổi hay xác minh phép phân tích thứ nguyên.
2. Chọn từ 2 đến 16 Edge đã xác nhận. Dùng **Add Edge origin** để thêm, **Remove** để bỏ một nguồn. Mỗi nguồn cần một tiền tố khác nhau và hai tín hiệu đang hoạt động đã được chia sẻ về Center. Không dùng lại cùng tín hiệu và không dùng tiền tố `total`. Nếu danh sách rỗng, kiểm tra quyền chia sẻ, trạng thái xác nhận, đơn vị và đồng bộ danh mục. Sau lỗi tải danh mục, dùng **Retry**.
3. Kiểm tra nguồn, tín hiệu và tên trường sinh ra. Mỗi giây, bộ tính tổng hợp riêng đánh giá các nguồn ngay cả khi giá trị không đổi. Dùng **Live preview** để kiểm tra đúng số nguồn và đúng công thức `tổng công suất / tổng tốc độ sản xuất`. Các trường trong Body mô tả đầu ra do bộ tính tạo. Chỉnh công thức ở Body không thay đổi quy tắc của bộ tính.
4. Đọc đồng thời `status`, `coverage` và `reason`. Ví dụ, `4/5` cho biết có một nguồn thiếu hoặc chưa đạt yêu cầu. Tổng và tỷ số trả `null`, không cộng dồn bốn nguồn còn lại. Kiểm tra quyền truy cập, tín hiệu, chất lượng GOOD và đồng hồ Edge. Thời gian dựa vào lúc Edge thu được giá trị. Mẫu quá 5 giây, có thời điểm trong tương lai hoặc chênh nhau quá 2 giây đều làm kết quả không đầy đủ. Ví dụ, `5/5` vẫn có thể đi kèm lỗi `TIME_SKEW`. Khi tổng tốc độ sản xuất bằng 0 hoặc âm, hai giá trị tổng vẫn có thể hợp lệ nhưng tỷ số sẽ là `null`.

**Tương thích khi nâng cấp.** Mô hình hai nguồn đã có giữ nguyên định dạng. Trước khi dùng nhiều hơn hai nguồn, cần nâng cấp đồng bộ trình soạn thảo, API và bộ tính Center. Phiên bản cũ chỉ hiểu hai nguồn và có thể xử lý cấu hình mới như mô hình thông thường, làm mất kiểm tra chất lượng. Trước khi hạ phiên bản, sao lưu cấu hình hiện tại, khôi phục phiên bản mô hình tương thích và kiểm lại tất cả hệ đích. Nếu cần giữ nhiều hơn hai nguồn, hãy hoãn hạ phiên bản.
