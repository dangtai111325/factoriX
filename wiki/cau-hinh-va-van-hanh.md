# Cấu hình và vận hành — biểu mẫu, kiểm tra và xác nhận

Quay lại [mục lục Wiki](README.md) hoặc [tra cứu nút trên Console](thao-tac-web-console.md). Các thao tác ghi dưới đây làm thay đổi hệ thống. Thử trên môi trường và nguồn được cấp quyền; không thử trên máy đang sản xuất chỉ để xem nút có tác dụng gì.

## Thêm tài sản, di chuyển và archive

Chọn một nút cha trong **Asset Hierarchy** rồi bấm **Add resource**. Xác nhận loại con hợp lệ, đặt tên hiển thị và mã ổn định, kiểm đúng Site trước khi lưu. Sau khi lưu, mở **Sub-units** của cha để xác nhận đúng nhánh. Nếu sai, mở **Edit**, không tạo thêm một tài sản trùng. **More** ở toolbar tác động đến mô hình; **More** ở thẻ tài sản chỉ tác động đến tài sản đang chọn. Khi dùng thao tác chuyển cha, kiểm đường dẫn mới và các màn hình đã lọc theo Site cũ; đọc thông báo nếu loại cha không hợp lệ hoặc tài sản do Edge khác quản lý. Trước khi dùng **Archive**, đọc xác nhận, kiểm con và liên kết phụ thuộc. Nếu chỉ muốn xem ít dữ liệu hơn, lọc hoặc thu nhánh thay vì archive.

**Import from MQTT topics…** dành cho việc tạo cây từ quy ước đặt topic. Kiểm preview, phân cấp và mã trước khi xác nhận. Đây không phải cách đăng ký thu thập từng topic; sau khi cây đúng, dùng **Add data** để khai báo địa chỉ và mapping. Nếu chỉ vừa mở dialog, dùng **Cancel** hoặc đóng mà không xác nhận.

## Connection: từ biểu mẫu đến tín hiệu đầu tiên

1. **New connection** bắt buộc có tên và Site; nếu chưa có Site, tạo Site ở Asset Hierarchy. Chọn đúng giao thức trước khi nhập endpoint. Khi sửa, kiểm phạm vi và các Job bị ảnh hưởng; đừng lấy cổng hoặc thông tin xác thực từ kết nối minh họa. Giữ kín thông tin xác thực, chỉ dùng biểu tượng **Show value / Hide value** ở môi trường riêng. Khi sửa và đã có bí mật cấu hình, không cần nhập lại chỉ để đổi tên. Với HTTP headers nhập cặp **Header name / Header value**; **Remove header** chỉ xóa cặp đang soạn trước khi lưu.
2. **Modbus TCP**: Host, cổng `1–65535`, Unit ID `0–247`, timeout `200–30000 ms`. Chọn register, datatype, byte/word order và quy tắc đánh địa chỉ trong wizard; số trên tài liệu PLC và địa chỉ protocol có thể lệch một vị trí. Với [OPC UA](opc-ua.md), nhập endpoint `opc.tcp://`, kiểm đúng Node ID. Profile bảo vệ dùng chứng thư hai ứng dụng và người dùng Anonymous. Chế độ None chỉ dành cho mạng thử nghiệm cách ly. Không gửi tài khoản vận hành qua chế độ đó.
3. **MQTT**: broker host, cổng `1–65535`, keepalive `5–3600 s`; username khi chọn tài khoản. Topic và payload path là cấu hình đọc, không phải địa chỉ broker. **HTTP**: Base URL `http://` hoặc `https://`, tên header khi dùng API key, username khi dùng Basic auth, timeout `200–30000 ms`, giới hạn ít nhất một request/phút. **WebSocket**: `ws://` hoặc `wss://`, timeout `200–30000 ms`; chọn định dạng message và mapping tương ứng. Với poll, chu kỳ phải đạt ngưỡng form theo từng giao thức; không tăng tần số để khỏa lấp lỗi timeout.
4. **S7, MC/SLMP, EtherNet/IP, FINS, ADS/AMS, BACnet/IP và SQL/Database**: đối chiếu loại kết nối, tuyến truy cập và mẫu địa chỉ ở [bảng giao thức](README.md#3-kết-nối-và-tín-hiệu). Dùng **Configure Address**, Browse và **Quick-Parse** nếu có; kiểm lại kết quả đã chuyển thành địa chỉ chuẩn trước khi map. Các tùy chọn xuất hiện theo giao thức, không sao chép nguyên cấu hình từ form giao thức khác. Với SQL, kiểm tài khoản chỉ đọc, tham số và preview một hàng Snapshot; zero/multirow không được hiểu là một giá trị hợp lệ.
5. Lưu, rồi chọn dòng Connection để mở chi tiết. **Test connection** đọc nguồn được cấp quyền; đối chiếu kết quả trước khi tạo Job. Tab **Jobs** cho phép **Pause / Resume** từng Job; không xóa Job đang có Field. Nút đóng chi tiết và các nút đóng thông báo chỉ đóng giao diện. Chọn **Add data from this**, đúng tài sản cùng Site, cấu hình **Address / Fields**, xem **Review**, rồi **Start collecting**. Nếu signal tồn tại nhưng không có dữ liệu, so thời gian mẫu, kiểu/đơn vị, chất lượng, trạng thái Job, Collector và lịch sử lỗi. Thay đổi cấu hình không sửa lại các giá trị lịch sử đã ghi.

### Sửa lỗi khi nhập địa chỉ

Khi tạo kết nối Modbus TCP, nhập tên máy hoặc IP vào **Host** và nhập cổng riêng. **Retries** nhận từ 0 đến 5 lần thử lại. Nếu có nhiều ô sai, bấm **Go to first error** để tới ô đầu tiên cần sửa. Mỗi lần sửa xong một ô, kiểm tra số lỗi còn lại. Chọn **Cancel** rồi **Discard changes** để bỏ bản nháp.

Nếu hệ thống từ chối cập nhật địa chỉ hàng loạt vì sai dữ liệu, các địa chỉ cũ được giữ nguyên. Số dòng cần sửa có thể ít hơn số lỗi vì một dòng có thể sai nhiều trường. Kiểm tra từng lỗi trên dòng đó trước khi áp dụng lại. Nếu có người vừa sửa cùng tín hiệu, tải lại danh sách và đối chiếu giá trị mới.

## Model, ghi lịch sử và dashboard

- **Model Designer:** chọn tài sản và thông tin model trong **Basics**. Trong **Body**, tạo trường có key rõ ràng rồi chọn kiểu hoặc tham chiếu; dùng gợi ý `$` trong Rule Editor thay vì nhập định danh không chắc chắn. Kiểm preview body, lỗi field và trạng thái nguồn. **Review** kiểm lại phạm vi trước khi lưu. Mở **Live body** để xác nhận field thực, không dùng preview làm bằng chứng mọi tín hiệu đã được ghi. Khi duplicate, kiểm lại rule và tài sản đích; model tạm dừng không đồng nghĩa connection bị dừng. [Xem Designer và ví dụ](README.md#4-data-models-và-rules).
- **Storage:** tạo theo thứ tự database → supertable → subtable. Đối chiếu precision thời gian và retention; định nghĩa cột và tag trên supertable, điền tag theo đối tượng trên subtable, rồi chọn nguồn/trường cần binding. So phạm vi và xem trước, kiểm trạng thái sau áp dụng. Chọn recording theo mỗi mẫu, khi đổi, hoặc theo chu kỳ; khi xem thiếu điểm, kiểm binding, trạng thái recording, tab lỗi ghi và phạm vi Historian. Không dùng archive/hủy cấu trúc để sửa biểu đồ. [Xem wizard và lifecycle](README.md#5-storage-và-historian).
- **Historian:** chọn `Raw`, `Stored` hoặc `Reconstructed` trước khi chọn series và khoảng giờ. Mở saved view hoặc lưu một view sau khi biểu đồ hợp lệ; đổi chế độ/series có thể làm tập kết quả thay đổi. Export chỉ xuất phạm vi được phép và đang chọn; kiểm timezone, range và độ phủ trước khi dùng thay dữ liệu nguồn.
- **Dashboard:** trong Studio chọn hoặc thêm widget, sau đó vào **Data** để gán nguồn tương thích kiểu. Thử **Preview** bằng khoảng giờ có dữ liệu; **Validate** để xử lý binding/thiết lập lỗi rồi **Save**. Chỉ **Publish** khi đúng revision cần dùng; mở lại từ danh sách hoặc Kiosk để kiểm giao diện người xem. Khi import hoặc dùng template, đối chiếu lại binding và biến trong hệ thống đích. [Xem Studio, widget và layout](README.md#6-dashboard-và-studio).

## Center, Edge và backfill

Xem [vận hành nhiều Edge trên một Center](van-hanh-edge-center.md) để đối chiếu quyền từng thao tác, gỡ và khôi phục tài sản, kiểm tra phạm vi chia sẻ và đọc Dashboard khi gián đoạn.

Kiểm fingerprint qua kênh tin cậy và làm đúng chiều ghép cặp ở [quy trình Edge/Center](README.md#7-edge-và-center). **Cancel / Back** đóng hoặc lùi bước chưa xác nhận; không coi là lệnh gỡ ghép đã thành công. Khi Center có quyền, chọn Edge và cha phù hợp trước khi **Save mount**. Không sửa/copy một cây mirror như cây nguồn thật.

Trong **Synchronization → Backfill**, chọn loại lịch sử (operational signal, managed signal, model snapshot hoặc recorded model field), nguồn/phạm vi và **From (local time) / To (local time)**. Kiểm timezone máy đang thao tác, đầu nhỏ hơn cuối và đúng Edge/Center. Preview phạm vi còn giữ, phạm vi đã nhận và số bản ghi ước tính còn thiếu; không coi ước lượng là kết quả đồng bộ. Chỉ gửi job khi đúng scope; theo dõi **Backfill Jobs**, **Progress** và **Sync Health**. **Cancel** ở dòng job là yêu cầu dừng job đó; không xóa phần đã được đồng bộ. Không dùng **Run Sync Now** như nút xem thử.

## Setup và Manager

Ở Setup, đọc từng mục prerequisite trước khi chọn Install; cổng xung đột, thiếu dung lượng, Docker chưa sẵn sàng và lỗi tải phải được xử lý đúng nguyên nhân. **Continue setup** dùng cho khởi tạo quản trị viên lần đầu; với instance đã có tài khoản, dùng Console/Login bình thường. Không nhập lại mật khẩu hay mã cài vào trang không phải địa chỉ instance đã xác minh.

Trong Manager, chọn instance theo URL/ID trước khi đọc trạng thái, bật/tắt runtime hoặc chạy kiểm tra. **Retry / Resume** tiếp tục bước đã dở khi đã sửa nguyên nhân; **Repair** dùng đúng bộ cài của instance, không dùng để đổi phiên bản. **Storage / Cleanup** kiểm dung lượng và xem đối tượng đủ điều kiện; không coi số liệu báo đọc là dung lượng sẽ tiết kiệm. Gỡ **keep data** chỉ bỏ runtime; xóa dữ liệu là thao tác khác có xác nhận riêng. [Xem các chế độ cài, bảo trì và gỡ](README.md#10-manager-vận-hành-dung-lượng-và-gỡ-cài-đặt).

## Phân cấp, dữ liệu và nguồn từ Edge

- Trong **Asset Hierarchy**, dùng **Insert** để chèn một cấp và kiểm preview trước khi lưu. Khi muốn bỏ một nút trung gian, dùng thao tác chuyển các con trực tiếp lên cha rồi archive nút đó. Nút có phụ thuộc trực tiếp hoặc xung đột sẽ bị chặn; hệ thống không tự chuyển signal hoặc xóa lịch sử.
- **Edit** hỗ trợ thuộc tính có kiểu và tùy chọn kế thừa qua cha chính. Dùng **Reset to inherited** để bỏ override. Với tài sản dùng chung, chọn **Reference** để giữ một định danh; **Clone** tạo định danh riêng và chỉ sao chép cấu hình an toàn, không sao chép kết nối, dữ liệu hay lịch sử.
- Trong **Storage**, có thể chọn Signal trực tiếp thay cho model field. Kiểm kiểu cột và trạng thái ghi; thông báo chờ không có nghĩa đã ghi thành công. **Stored** chỉ hiển thị bản ghi Historian xác nhận. **Latest** là giá trị gần nhất, không phải lịch sử; chính sách LATEST không đồng bộ lịch sử.
- **Dashboards → Remote (Edge)** hiển thị revision đã publish, chỉ đọc, theo quyền và nguồn Edge. Nếu tài liệu hoặc nguồn không ánh xạ được, hoặc dashboard cần bộ chọn nguồn động không hỗ trợ ở Center, mở dashboard tại Edge. Gợi ý thay binding chỉ áp dụng khi người dùng sửa bản nháp; revision đã publish không tự thay đổi.
- Trong **Overview / Fleet**, phân biệt chất lượng nguồn, tuổi mẫu, trạng thái kết nối và tồn đọng đồng bộ. Số liệu độ trễ trên màn hình là ảnh chụp mẫu dữ liệu hiện tại, không phải chứng nhận SLO. Backfill ô chưa xác định không được hiểu là 0.

## Giao diện tổng quan

Cả Edge và Center giữ Overview gọn, không có hai panel chẩn đoán độ trễ và quarantine chi tiết. Center có Edge fleet trong Pipeline & infrastructure health. Trong Signals chọn All factories hoặc từng nhà máy; dashboard từ Edge chỉ được liệt kê ở Center. Dấu gạch ngang ở chỉ số pending là chưa xác định, không phải bằng 0.

Trên cả Edge và Center, **Signals → Table** và **Live** hiển thị tối đa 100 tín hiệu một trang. Chọn số trang hoặc dùng **Previous** và **Next**. Bộ lọc, sắp xếp và tổng số áp dụng cho toàn bộ danh mục. Ở Edge, ô chọn trên tiêu đề bảng chỉ chọn các dòng sửa được ở trang hiện tại. Sau khi chọn cả trang, **Select all … matching across pages** mở rộng vùng chọn sang các trang còn lại. Khi thay đổi trang hoặc bộ lọc, kiểm tra số dòng ngoài trang vẫn đang được chọn trước khi sửa hàng loạt. **Clear selection** bỏ toàn bộ lựa chọn.

Preview factory restructuring chỉ kiểm kê, không sửa cây. Xóa vĩnh viễn resource, signal và model chưa được mở mặc định; Archive là thao tác riêng, không thay cho xóa vĩnh viễn. Cần xác minh phục hồi và hoàn tất kiểm thử trước khi mở thao tác xóa hoặc đổi cấu trúc thực tế.

### Thay phiên bản trên bản cài hiện hữu

Trước khi dừng thu thập, xác minh đúng nhà máy, phiên bản đang chạy, dung lượng lưu tạm, hàng đợi và khả năng quay lại phiên bản trước. Giữ nguyên định danh, volume, mạng và ghép nối của từng bản cài. Không chạy hai bộ thu cùng một nhà máy trong lúc chuyển. Sau khởi động, kiểm tra lần đọc mới, số nguồn đang hoạt động và tiến độ đồng bộ của từng Edge. Ghi riêng khoảng thời gian ứng dụng không thu được mẫu. Xem [cách đối chiếu dữ liệu và lịch sử](van-hanh-edge-center.md).
