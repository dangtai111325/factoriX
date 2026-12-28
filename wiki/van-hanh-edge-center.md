# Vận hành nhiều Edge trên một Center

Một Edge đại diện cho nơi thu thập dữ liệu. Khi đường truyền về Center ngừng hoạt động, nhân viên nhà máy vẫn có thể dùng Edge và lưu lịch sử tại chỗ theo cấu hình của nhà máy. Center dùng các nguồn được chia sẻ để theo dõi, so sánh và tính chỉ số chung. Hãy mở đúng node trước khi thay đổi cấu hình.

## Ai có thể làm gì?

| Đối tượng | Đọc | Tạo và ghi | Sửa | Gỡ hoặc xóa |
|---|---|---|---|---|
| Máy, dây chuyền và tín hiệu do Edge quản lý | Tại Edge và phần được chia sẻ ở Center | Chỉ tại Edge | Đổi tên, di chuyển hoặc đổi liên kết tại Edge | Archive ở Edge. Center loại khỏi cây dùng được sau khi đồng bộ |
| Cha chung và vị trí gắn nhánh | Center | Tạo cha và gắn Plant trên Center | Thay đổi vị trí gắn ở Center | Gỡ liên kết trước khi bỏ cha. Gỡ liên kết giữ nguyên cây tại Edge |
| Điểm thu và kết nối thiết bị | Kiểm tra tại Edge. Center chỉ có thông tin được phép | Cấu hình tại Edge | Tại Edge | Kiểm tra nguồn phụ thuộc trước khi tắt. Center không gửi lệnh xuống thiết bị |
| Quyền chia sẻ và sao chép | Xem cả hai đầu | Edge giới hạn nguồn xuất. Center chọn loại dữ liệu cần nhận | Cấu hình theo nguồn, chờ xác nhận | Dừng truyền và thu quyền có hiệu lực khác nhau |
| Dashboard và mô hình | Bản do nơi khác chia sẻ chỉ đọc | Tạo nội dung riêng ở từng node | Sửa bản nháp ở nơi sở hữu | Gỡ nội dung cục bộ không làm mất dữ liệu gốc ở nơi khác |
| Lịch sử và kho lưu | Theo nguồn, quyền hiện hành và loại lịch sử | Mỗi node ghi vào kho do mình quản lý | Chọn chu kỳ và lưu giữ tại node đó | Kiểm tra phụ thuộc trước khi dọn. Không thao tác trực tiếp bảng hệ thống |

## Gắn các cơ sở dưới cùng một khu vực

1. Trên từng Edge, kiểm tra đường dẫn trong **Asset Hierarchy**. Nếu cần thêm một tầng ở trên, chọn **More actions → Insert parent above…**. Đọc bản xem trước và kiểm tra chuyển loại Site thành Plant nếu được đề nghị.
2. Tại Center, tạo Enterprise và Area chung. Trong **Edge Instances**, chọn đúng Edge, xem trước nhánh và gắn **Plant** vào Area đó. Lặp lại cho từng Edge cần gắn. Kiểm tra tên Edge ở đầu nhánh cùng dải màu kéo xuống các con. Màu hỗ trợ đọc nhanh. Dùng tên, đường dẫn và định danh khi có nhiều máy cùng tên.
3. So sánh số tín hiệu của từng nhà máy trong **Signals** và mở một máy mẫu. Các phím chỉnh sửa trên nhánh Edge bị chặn. Muốn tạo thêm một nút cục bộ, hãy chọn cha cục bộ trước.

Các Area cùng tên ở Center và trên mỗi Edge vẫn có ID riêng. Kiểm tra đường dẫn của nhánh cần gắn, quan hệ cha con hợp lệ và các nguồn sẽ bị ảnh hưởng. Việc thay đổi một nhánh không làm thay đổi các nhánh khác. Một máy mới cùng tên không tự thay nguồn trên Dashboard.

## Thay đổi cây và khôi phục

| Thao tác ở Edge | Cách làm và kết quả cần kiểm tra |
|---|---|
| Đổi tên | Đổi tên hiển thị, kiểm tra ID, nhánh và nguồn liên kết. Đợi đồng bộ rồi kiểm tra tab Center |
| Di chuyển | Chọn **Move…**, chọn cha và xem đường dẫn mới. Các con đi theo tài sản. Kiểm tra lại quy tắc chia sẻ kế thừa |
| Bỏ tầng trung gian | **Archive… → Promote … & remove** khi bản xem trước cho phép. Đọc danh sách con trực tiếp và đích. Tầng cũ được lưu trữ, các con lên một cấp |
| Máy ngừng sử dụng | Xem trước số tín hiệu và mô hình bị ảnh hưởng. **Archive** ngừng thu thập. Giữ bằng chứng lịch sử theo chính sách lưu giữ. Đừng xác nhận khi chưa xử lý các mô hình phụ thuộc |
| Khôi phục | Dùng **Undo** ngay hoặc **More hierarchy actions → Archived resources…**. Tìm theo mã, kiểm tra đường dẫn và chọn **Restore**. Kiểm tra lại thu thập và các liên kết có thể bị bỏ qua. Mô hình đã archive cần xử lý riêng |
| Khôi phục một tầng đã thăng cấp con | Tầng được phục hồi ở mức gốc nếu không còn cha. Dùng **Move…** đưa nó về cha thích hợp rồi đưa từng con về lại. Không tự đảo những thay đổi cây đã xảy ra sau đó |

Nếu hai người cùng di chuyển máy và lưu trữ nhánh đích, thao tác hoàn tất trước quyết định trạng thái cây. Khi nhánh đã lưu trữ, hãy khôi phục nhánh rồi mới chuyển máy vào. Khi máy đã chuyển vào, hãy xử lý các node con còn hoạt động trước khi lưu trữ nhánh. Nếu thấy cảnh báo xung đột, tải lại cây ở Edge và kiểm tra đường dẫn trước khi thử lại.

Khi đang offline, Center có thể còn thấy cấu hình cũ. Sau khi kết nối lại, đối chiếu đúng Edge và phiên bản catalog đã áp dụng. Không ghép lại chỉ vì dữ liệu chưa cập nhật.

## Chọn dữ liệu và kiểm chứng quyền

- Tại Edge mở **Center Connection → Edit sharing**. Dùng đường dẫn đầy đủ và ID, chọn **Show denied only** trước khi lưu. Loại trừ một nhánh bao gồm cả các con. Chọn phạm vi trống không có nghĩa cho phép toàn bộ.
- Với phạm vi giới hạn hoặc có ngoại lệ, danh sách Dashboard từ xa và cấu trúc kho của Edge có thể biến mất hoàn toàn. Các tài liệu này có thể chứa tên và biểu thức thuộc ngoài phạm vi. Dashboard cục bộ tại Center vẫn tồn tại và phải chỉ ra nguồn không còn dùng được.
- **LATEST** cập nhật giá trị mới nhất. Các thay đổi trung gian có thể được gộp. **FULL_HISTORY** áp dụng theo loại lịch sử được chọn. **LOCAL_ONLY** chặn chuyển dữ liệu nguồn áp dụng. Cho phép chia sẻ trở lại không tự cấp dữ liệu lịch sử từng bị từ chối.
- Chọn **Synchronization → Backfill**, đúng nguồn và khoảng thời gian. Xem **Preview** trước khi chạy. Đối chiếu múi giờ, loại dữ liệu, chất lượng và số mẫu sau khi công việc hoàn tất. Bản ghi mới đến trong khi bù là bình thường.
- Khi có quyền tạo kho tại Center, **Stored** của một liên kết ghi tại Center chỉ phản ánh các lần Center thực sự ghi. Lịch sử lưu tại Edge, bản sao FULL_HISTORY và kho tự ghi tại Center có thể có số mẫu khác nhau. Chọn đúng bảng, cột và đơn vị khi có nhiều liên kết.

## Đọc Dashboard trong ca trực

Trong Studio, chọn **Latest values**, gắn tín hiệu thật của các Edge và bật **Edge status and freshness for bound signals**. Mỗi Edge được tính một lần. Tử số đếm nguồn vừa GOOD vừa FRESH trên tổng tín hiệu thấy được của Edge, kể cả những nguồn ngoài widget. **Oldest reading** là tuổi lần thu cũ nhất có thời điểm. Chỉ số này gồm cả thời gian chờ lấy mẫu. Thanh **Data fresh** phía trên đếm nguồn Dashboard theo cách riêng và có thể gộp nhiều trường của cùng một mô hình.

Để so sánh các cơ sở, chọn **Time series** và gắn các nguồn có lịch sử cùng đơn vị. Sau khi chọn nguồn trong danh sách phải bấm **Add to selected widget**. Dùng **Operational** cho lịch sử thu thập và **Recorded** cho trường đã có liên kết ghi. **Preview → Validate → Save → Publish** tạo phiên bản cho Viewer. Mở từ danh sách, tải lại và so sánh với Historian ở cùng khoảng thời gian.

Khi dùng mô hình tổng hợp nhiều nguồn, xem đồng thời độ phủ, trạng thái và lý do. Đủ mọi nguồn vẫn có thể lệch thời gian. Khi tổng không hợp lệ, giữ ô trống. Chất lượng Good của trường trạng thái chỉ cho biết đã nhận được thông tin chẩn đoán. Không diễn giải số cũ hoặc dấu gạch ngang thành sản lượng bằng 0.

| Dấu hiệu | Kiểm tra tiếp |
|---|---|
| ONLINE nhưng dữ liệu cũ | Xem Local Paused, Center Paused, Security Suspended và thời điểm thu tại Edge. Heartbeat vẫn có thể đến khi truyền dữ liệu tạm dừng |
| Mất liên lạc với Center | Giá trị cũ có thể còn trên màn hình. Chờ trạng thái mới trước khi sử dụng. Kiểm tra Edge tại chỗ |
| UNAUTHORIZED hoặc thiếu liên kết | Kiểm tra chia sẻ ở Edge và chính sách tại Center. Chỉ thay liên kết sau khi xác nhận đúng thiết bị và ID |
| TIME_SKEW | Khoảng lệch giữa các nguồn vượt ngưỡng cho phép. Đối chiếu đồng hồ, chu kỳ lấy mẫu và thời gian vận chuyển |
| AGE_EXCEEDED | Có đầu vào quá hạn. Xem tuổi mẫu và thời điểm ghi mới nhất từng nguồn |
| Lịch sử bị đứt đoạn | Kiểm tra mode và tiến độ bù. Khi Center ngừng chạy, mô hình tính tại Center không tạo mẫu dù Edge vẫn thu. Giữ khoảng trống này |

Xem thêm [hướng dẫn sử dụng](README.md), [thao tác trên Web Console](thao-tac-web-console.md) và [cấu hình vận hành](cau-hinh-va-van-hanh.md).

## Đơn vị do người cấu hình chọn

- Trong **Add Data**, nhập đơn vị ở cột **Unit (optional)** của từng tín hiệu. Để trống nếu không có đơn vị. Tên, địa chỉ PLC và hậu tố của mã tín hiệu không quyết định đơn vị. **Unit ID** của Modbus là địa chỉ thiết bị.
- Tại Edge sở hữu tín hiệu, dùng **Signals** để sửa đơn vị. Khi sửa hàng loạt, đánh dấu thay đổi đơn vị và xóa nội dung nếu muốn bỏ nhãn. Kiểm tra đồng bộ catalog ở Center và các widget có nhãn riêng. Thay nhãn không đổi giá trị số hay tự quy đổi lịch sử.
- Khi dùng mẫu tổng hợp sản lượng và năng lượng của nhiều Edge, nhập ba đơn vị cho lưu lượng, công suất và suất tiêu hao. Chọn tín hiệu có đơn vị khớp chính xác. Người cấu hình chịu trách nhiệm về tính tương thích của phép chia. Các chữ mờ trong ô nhập chỉ là ví dụ. Không chọn đơn vị thay cho dữ liệu đầu vào còn thiếu.

## Chọn nhiều nguồn trong Dashboard Studio

Trong cùng phiên sửa dashboard, mở **Data**, mở tới máy cần dùng rồi chọn nguồn. Khi đổi widget hoặc quay lại từ bảng công cụ khác, Studio giữ loại nguồn, nhánh tài sản và mô hình đã mở cùng vị trí cuộn riêng của mỗi danh sách. Xóa từ khóa tìm kiếm để trở về cây. Bộ lọc kiểu dữ liệu vẫn theo widget đang chọn. Đóng trình sửa sẽ kết thúc phiên này. Việc ghi nhớ vị trí không lưu giá trị đo hay cấp lại quyền cho nguồn đã bị thu hồi.

## Khi bộ lọc kết nối không tìm thấy tín hiệu

Nếu lọc theo nhà máy có dữ liệu nhưng lọc theo kết nối lại trống, kiểm tra bộ lọc còn lại và phạm vi chia sẻ. Tại Edge đang hoạt động, mở **Center Connection → Sync Catalog Now**. Đợi Center xác nhận, rồi kiểm lại tên kết nối và số tín hiệu ở đúng nhà máy. Việc gửi lại danh mục không sửa giá trị đo, quyền chia sẻ hay chính sách lịch sử. Edge tự gửi lại danh mục khi tiến trình đồng bộ khởi động để đối chiếu cả các liên kết có thể thiếu sau khi nâng cấp.

## So sánh tín hiệu giữa các cơ sở

Trong **Signals → Live**, chọn **Trend** trên tối đa bốn thẻ. Có thể đổi trang để chọn tín hiệu khác. Mỗi nhãn cho biết nguồn và máy khi có thông tin. Bấm vào nhãn để bỏ một đường, hoặc **Clear all** để bỏ toàn bộ. Chọn **15m**, **1h** hay **6h**. Kéo một khoảng trên biểu đồ để phóng to, dùng **Reset zoom** để trở về cửa sổ trượt. Khi chọn một điểm, kiểm tra cả thời gian, đơn vị và chất lượng.

Biểu đồ truy vấn lịch sử vận hành qua Historian. Điểm hiện tại trên thẻ không đảm bảo có lịch sử. Nếu thấy **Latest only**, kiểm tra chính sách của đúng nguồn. Khoảng thiếu, tín hiệu trạng thái và các đơn vị khác nhau dùng cách thể hiện của Historian. Nếu truy vấn thất bại, giao diện báo lỗi riêng với trường hợp không có mẫu.

Trong Studio, tìm theo mã máy, tín hiệu, tên Edge hoặc đường dẫn tài sản. Các máy trùng tên thuộc các nguồn khác nhau hiển thị thành nhóm riêng. Cây chỉ hiện các nhánh có nguồn phù hợp với bộ lọc kiểu giá trị.

### Đối chiếu độ trễ trên trang Connections

**Last signal read** là thời điểm thu mới nhất trong các tín hiệu đang được phép xem của đúng kết nối và đúng Edge. Giá trị đứng yên vẫn có thể được đọc mới. Dấu gạch ngang xuất hiện khi chưa có thời điểm đọc hợp lệ. Một tín hiệu mới không bảo đảm các tín hiệu còn lại đều mới. Vào Live để xem tuổi và chất lượng từng điểm.

Trong chi tiết kết nối, **Last reported success** là mốc thành công mà dịch vụ kết nối báo lần gần nhất. Mốc này có thể cập nhật chậm theo chu kỳ làm mới cấu hình. Dùng trạng thái kết nối, thời gian thu và thời gian sự kiện riêng khi điều tra trễ.

### Lọc và xuất tín hiệu

Trên Signals, tìm theo mã hoặc tên tín hiệu, máy, Edge hay kết nối. Với máy trùng tên, kiểm tra cả nhãn Edge trên danh sách chọn. Bộ lọc cây áp dụng cho nhánh, còn danh sách Resource giới hạn đúng tài nguyên.

**Export CSV** hiển thị số dòng sẽ xuất theo thứ tự sắp xếp đang chọn trên mọi trang. Nếu đã đánh dấu một số dòng ở Edge, chỉ các dòng được đánh dấu và còn khớp bộ lọc mới được xuất. Khi không còn dòng phù hợp, nút xuất bị khóa. Các cột cuối tách tên Edge, kết nối, mã thiết bị, ID tín hiệu tại nơi xuất, ID hệ thống nguồn và ID tín hiệu gốc khi có. Đơn vị bỏ trống vẫn để trống.

### Khi phiên xem dữ liệu kết thúc

Nếu yêu cầu dữ liệu trả về lỗi phiên, web kiểm tra lại trạng thái đăng nhập. Khi máy chủ xác nhận phiên không còn hiệu lực, ứng dụng yêu cầu đăng nhập lại. Không tự gửi lại thao tác ghi. Trước khi rời máy, lưu thay đổi đang chỉnh sửa. Khi mạng bị gián đoạn, kiểm tra thời điểm làm mới thành công gần nhất trước khi sử dụng số liệu.

### Khi nhiều tín hiệu cùng bị trễ

So thời điểm đọc tại Edge với thời điểm nhận ở Center trên cùng tín hiệu. Nếu máy vẫn báo online, kiểm tra thêm số bản ghi chờ, tốc độ tiến của checkpoint và chênh lệch bộ đếm deadlock PostgreSQL giữa hai lần đo. Một giao dịch bị hủy do khóa chéo có thể tạo khoảng trễ dù hàng đợi đã về 0 khi mở giao diện. Bộ đếm cộng dồn từ trước khi nâng cấp nên cần ghi cả hai mốc.

### Theo dõi đồng bộ và biểu đồ dài

Trên Center, **Transmitting** cho biết dữ liệu đang được chuyển. Vài bản ghi chờ trong lúc truyền là bình thường. Khi thấy **Synchronization delayed**, đọc dòng bên dưới để phân biệt Edge đang đồng bộ bù với tín hiệu cũ hoặc đến chậm. Mở **Edge Instances** để đối chiếu trạng thái, lần ghi lịch sử cuối và phiên bản chính sách. Kiểm tra **Sync Health** nếu hàng chờ gửi hoặc nhận lâu hơn 12 giây, hoặc phía gửi có hơn 500 bản ghi chờ. Đồng bộ lần đầu và chính sách chưa áp dụng đủ cũng có thể làm tăng số Edge cần đồng bộ. Không chạy Backfill chỉ vì thấy có dữ liệu đang truyền.

Trên Edge, kiểm tra **Center Connection** và **Synchronization → Sync Health**. Khi chưa có heartbeat thành công đầu tiên, liên kết đã ghép hiện `PAIRING`. Nếu quá 20 giây kể từ heartbeat thành công gần nhất, cả hai phía đánh giá liên kết là `OFFLINE` khi đọc lại trạng thái. Heartbeat mới đưa liên kết về `ONLINE`. Đợi đến lượt làm mới tiếp theo của tab hoặc chọn **Refresh**. Mất liên kết không xóa ghép nối và Edge vẫn thu thập cục bộ.

Trạng thái kết nối và chính sách đồng bộ là hai thông tin riêng biệt. **Pause local sync** và **Resume local sync** chỉ thay đổi lựa chọn của Edge. Khi kết nối trở lại, xem **Progress** để kiểm tra hàng đợi và số thứ tự đã áp dụng. Liên kết `ONLINE` vẫn có thể đang xử lý dữ liệu tồn đọng hoặc tạm dừng theo chính sách.

Edge Instances, chi tiết Edge, Center Connection, tiến độ đồng bộ, danh sách backfill và Sync Health tự đọc lại trạng thái sau mỗi 10 giây khi tab đang hiển thị. Khi quay lại tab, ứng dụng đọc ngay. Lỗi làm mới có cảnh báo vì số liệu trên màn hình có thể cũ. Các thao tác cấu hình dùng nút lưu riêng. Khi chỉnh chính sách, dùng Refresh có chủ đích để nạp lại cấu hình.

Đường xu hướng số có nhãn **Aggregated** dùng trung bình theo khoảng, kèm số mẫu, cực tiểu, cực đại và giá trị cuối. Đầu vào gồm các mẫu GOOD và UNCERTAIN có giá trị. Khoảng trống không được nội suy. **Partial history** cho biết phạm vi xác nhận chưa đầy đủ hoặc có khoảng thiếu. **Point limit reached** báo đã chạm giới hạn điểm trả về. Thu hẹp vùng thời gian khi cần xem từng mẫu. Tệp xuất Raw giữ dạng sự kiện riêng lẻ.

### Tìm đúng máy khi nhiều nhà máy dùng chung mã

Dùng Ctrl+K, nhập mã và tên Edge, ví dụ **PT-17 North** nếu Edge có tên North. Kết quả hiển thị nguồn trước khi mở máy hoặc tín hiệu. Trong Knowledge Graph, Enter đưa máy và nhóm tín hiệu vào tầm đọc. Nhấn tiếp để tới kết quả kế tiếp. Shift+Enter quay lại. Dùng hai nút mũi tên nếu thao tác bằng chuột. Fit the graph trở về toàn cảnh. Màu và tên Edge trên thẻ máy tương ứng với nhánh trong cây tài sản.

### Đối chiếu trong Historian

Dải Live stream (Raw) và danh sách đã chọn hiển thị cùng nhãn nguồn. Khi hai nhà máy có cùng mã máy, kiểm tra tên Edge trước khi so giá trị. Số trên tab Records là số hàng có trong bảng trước khi lọc. Mỗi khoảng tổng hợp là một hàng. Khi xuất, số lần đọc gốc trong các khoảng có thể lớn hơn số hàng trên tab. Luồng Live không cộng mẫu vào số hàng lịch sử.

### Xác nhận phạm vi lịch sử

Kiểm chính sách từng nguồn. Chỉ chia sẻ giá trị mới nhất sẽ không tự cấp quyền đọc toàn bộ lịch sử. Đối soát cùng khoảng thời gian trên Edge, sổ nhận và kho vật lý của Center theo định danh, thời điểm và chất lượng. Khi thấy thiếu mẫu, so giờ nguồn và giờ thu trước khi yêu cầu backfill. Dùng [quy trình nghiệm thu liên kết](../harness/runbooks/edge-center-acceptance.md#use-a-site-independent-baseline) để tự đo trên cấu hình thực tế.

### Kiểm tra khi dữ liệu đứng yên

Mở cùng một tín hiệu trên Edge và Center. Kiểm tra nhãn Edge, đường dẫn thiết bị, chất lượng và **Last read**. Giá trị không đổi vẫn có thể được đọc đều. **Last change** có thể cũ hơn lần đọc gần nhất. Với OPC UA, thời gian tại nguồn còn phụ thuộc cách thiết bị đóng dấu thời gian. Một kết nối báo **Online** chưa chứng minh dữ liệu vừa về tới biểu đồ.

Nếu chỉ một đường truy cập bị đứng, so sánh thời điểm đọc mới ở HTTP và HTTPS theo chính sách truy cập của nhà máy. Ghi lại mốc giờ, nguồn và trang gặp lỗi để người vận hành đối chiếu. Khi có thông báo mất sự kiện, trình duyệt yêu cầu lại trạng thái mới. Trên dashboard nhiều nhà máy, thay đổi thế hệ dữ liệu ở một Edge chỉ làm mới lịch sử thuộc nguồn đó.

### Đọc tiến độ chuyển lịch sử

Trong **Synchronization → Backfill**, chọn đúng nhà máy, loại lịch sử và khoảng giờ. Khi danh sách Edge đổi thứ tự, lựa chọn vẫn gắn với nhà máy cũ. Nếu nguồn biến mất, chọn lại và xem trước lần nữa. Khoảng truy vấn gồm mốc đầu, loại mốc cuối. Khi mất phản hồi, kiểm tra danh sách công việc trước. Gửi lại từ cùng biểu mẫu với yêu cầu giữ nguyên dùng lại mã yêu cầu. Sau khi đóng hoặc tải lại trang, kiểm tra công việc đã tạo trước khi gửi yêu cầu khác.

**Progress** hiển thị hàng chờ theo nguồn. **COMPLETE** cho biết Edge đã xử lý xong việc tạo dữ liệu chuyển đi. Để xác nhận lịch sử đã về, kiểm tra tiến độ áp dụng, khoảng trống và bản ghi ở Center trong đúng khoảng thời gian. Khi hết dung lượng hàng chờ, Edge giữ vị trí để tiếp tục. Nếu nguồn hoặc quyền thay đổi, xem phần chưa hoàn tất và kiểm lại phạm vi trước khi yêu cầu mới. Việc chỉ chia sẻ dữ liệu mới nhất không tự tạo lịch sử cho các tín hiệu đó.

Khi xem trước trên Center, hai mốc của khoảng đã nhận chỉ thể hiện dữ liệu đối chiếu được cho nguồn, loại lịch sử và thế hệ hiện tại. Vẫn có thể có khoảng trống ở giữa. Mốc trống hoặc ước tính chưa có nghĩa là chưa đủ thông tin. Kiểm tra dữ liệu còn được lưu ở Edge trước khi yêu cầu bù.

Nếu có nhiều nhà máy cùng tên, đối chiếu mã nhận diện bên cạnh tên. Khi hủy, đọc trạng thái thực tế mà Center trả về. Công việc có thể vừa hoàn thành trước khi Center nhận yêu cầu hủy. Việc hủy không xóa dữ liệu đã chuyển. Nếu mất phản hồi, mở lại danh sách công việc trước khi quyết định gửi yêu cầu mới.

### Khi thế hệ dữ liệu thay đổi trong lúc đồng bộ

Nếu epoch đổi giữa lúc đọc cấu hình và lấy dữ liệu đã commit, Edge yêu cầu đồng bộ lại phiên Live. Có thể thấy trạng thái kết nối chuyển tiếp trong lúc nhận snapshot mới. Edge vẫn lấy các thay đổi theo thông báo. Khi đã đọc toàn bộ trạng thái mới nhất trong một lượt đối soát định kỳ, Edge không cần đọc lại cùng tập khóa trong lượt đó. Kiểm tra tuổi dữ liệu và tiến độ lịch sử riêng sau khi phiên ổn định. Không reset dữ liệu để xử lý một lần đổi epoch.

### Nhiều tín hiệu của cùng một job bị thiếu nhịp

So sánh lịch sử đã đóng trên Edge và Center, rồi đối chiếu log Edge theo giờ UTC.
Với chu kỳ POLL hoàn thành trễ, tìm `Poll overrun` cùng mã job. Trường `lag_ms`
là thời gian bắt đầu muộn so với lịch, `read_ms` gồm lấy kết nối, đọc và ánh xạ,
`emit_ms` là thời gian chuyển mẫu cho bộ phát. Mỗi job ghi tối đa một cảnh báo
loại này mỗi phút. Lần đọc lỗi vẫn đi theo luồng báo lỗi và thử lại hiện có.
Các số đo bao gồm thời gian chờ tác vụ bất đồng bộ. Muốn xác định lỗi thiết bị
hay đường truyền cần thêm số đo ở đầu kia. Không lấp khoảng trống bằng mẫu cũ.

### Đối chiếu CSV trong Signals

Trong tệp xuất từ Edge, `signal_id` là ID tại nhà máy. Với một dòng mirror ở
Center, `signal_id` là ID ánh xạ tại Center, `origin_signal_id` là ID tín hiệu
trên Edge và `origin_installation_id` xác định Edge. Dùng cặp ID nguồn để đối
chiếu kể cả khi hai nhà máy đặt tên giống nhau. Các dòng cục bộ có thể để
trống hai cột nguồn. Hai lần xuất cách nhau có thể có giá trị mới khác nhau.

### Đối chiếu tín hiệu khi Center nhận cập nhật

Khi kiểm tra hai tín hiệu trùng tên, đối chiếu cả nhãn Edge và thời điểm thu. Center kiểm tra lại quyền đọc bản sao trước khi chuyển giá trị mới tới màn hình. Nếu phạm vi chia sẻ đã đổi, làm mới danh sách và kiểm tra chính sách của đúng nguồn. Không lấy giá trị của một nguồn trùng tên để thay cho tín hiệu không còn được chia sẻ.
