# Web Console — cách dùng và ý nghĩa các điều khiển

Đọc cùng [hướng dẫn sử dụng theo quy trình](README.md). Tên tiếng Anh dưới đây là nhãn cần tìm trên màn hình. Tên tài sản, số liệu và trạng thái thay đổi theo hệ thống, quyền và vai trò Edge/Center. Khảo sát 1.0.0 đã xem màn hình bằng phiên Edge có sẵn, chỉ chọn mục hoặc mở rồi đóng menu, không thử thao tác ghi trên hệ thống đang vận hành. Các chức năng sửa, xóa, xuất, publish và đồng bộ dưới đây là hướng dẫn sử dụng, không phải kết quả nghiệm thu tại hệ thống đó.

## Bắt đầu và điều hướng

1. Giải nén **toàn bộ** gói vào thư mục có quyền ghi. Kiểm SHA-256 trước khi mở `Setup-Windows.exe` hoặc `setup-linux.sh`; chuẩn bị Docker như [hướng dẫn cài](README.md#online-install). Chọn đúng địa chỉ truy cập, xem kế hoạch và xác nhận cài. Không cài đè lên appliance đang chạy.
2. Trong Setup hoặc FactoriX Manager, chọn đúng instance và bấm **Continue setup**. Dùng địa chỉ local hoặc HTTPS đã xác minh. Chọn đúng vai trò: **Edge** thu dữ liệu tại chỗ; **Center** nhận và tổng hợp từ Edge. Tạo tài khoản quản trị đầu tiên; **Generate strong password** tạo mật khẩu để lưu riêng. Không dùng địa chỉ HTTP LAN để tạo admin. Khi cài đã sẵn sàng, dùng tài khoản vừa tạo để vào Console; khi URL setup mở ngoài phiên Manager, trở lại Manager thay vì tự tìm mã setup.
3. Logo **FactoriX** về Overview. Dùng nhóm **Asset Model**, **Data Collector**, **Historian & Storage**, **Edge** hoặc **Administration** trên thanh trái; **Data Models** và **Dashboard** mở trực tiếp. Ở màn hình hẹp dùng **Open navigation**. Breadcrumb chỉ vị trí, badge Edge/Center chỉ vai trò, không phải quyền tài khoản.
4. **Ctrl+K** hoặc ô tìm kiếm mở danh sách tìm chung tài sản, signal, connection và model. Từ hai ký tự, **Historian & Storage** tìm thêm đối tượng lưu trữ. Khi đổi từ khóa, kết quả lưu trữ cũ biến mất ngay, kể cả khi dùng **Enter**. **Esc** đóng. Nút trạng thái **Collector** dẫn tới Connections; chuông **Recent faults and activity** mở hoạt động gần đây, không phải bảng điều khiển alarm. Menu tài khoản có **Change password** (nhập mật khẩu hiện tại và xác nhận mật khẩu mới, không chia sẻ), **About FactoriX** (xem phiên bản, **Close** để đóng), **Sign out** (kết thúc phiên). **Sign out** ở cuối sidebar có cùng mục đích. Không dùng tài khoản quản trị chung khi có quy trình cấp tài khoản của tổ chức.

### Khi chưa tìm thấy dữ liệu

- Phân biệt danh sách rỗng với kết quả tìm kiếm rỗng. Xóa bộ lọc và kiểm tra phạm vi tài sản. Người chỉ xem có thể cần người có quyền tạo nguồn, mô hình hoặc xuất bản dashboard.
- Trong **Knowledge Graph**, chọn tài sản rồi dùng **Zoom to** để xem gần vùng đang quan tâm. Vị trí các nút vẫn được giữ. Ở bước **Review** khi thêm dữ liệu, liên kết bên cạnh địa chỉ có vấn đề đưa về trường cần kiểm tra khi xác định được đúng dòng.
- Với **Synchronization**, nếu lượt đọc chính quá hạn, kiểm tra kết nối rồi thử tải lại. Việc làm mới trạng thái không gửi lại lệnh đồng bộ. Với **Ad Hoc Trend**, tệp CSV xuất các mẫu trả về trong khoảng đã chọn. Bộ nhớ mẫu của mô hình có thể ngắn hơn khoảng yêu cầu.
- Khi dùng chung máy trạm, đăng xuất khi rời máy. Sau thiết lập ban đầu, trang đăng nhập chỉ hiển thị các lựa chọn khả dụng.

### Đọc Overview

- **Refresh** đọc lại màn hình; **Add data** mở wizard, chưa tạo tín hiệu ở bước này. Dòng **Updated … ago** là tuổi của ảnh chụp trạng thái, không phải tuổi mỗi giá trị.
- **Resources / Hierarchy**, **Signals / Signals**, **Connections / Manage**, **Data Models / Catalog** dẫn tới màn hình chi tiết tương ứng. Tổng tài nguyên, số signal đúng chất lượng, connection online và model running là các bộ đếm khác nhau; không so sánh như cùng một mẫu số.
- **Pipeline & infrastructure health**: Collector đọc, broker chuyển lô, storage ghi. **Queue backlog** là việc chờ, **Ingestion quarantine** là mục luồng thu thập bị giữ lại để xử lý; khác **Replication quarantine** trên Edge Sync và không phải dữ liệu đã xác nhận ghi. **Data delayed** có thể xuất hiện dù connection online. **View connections** giúp khoanh nguồn.
- **Signals** hiển thị số Good trên tổng tín hiệu đang thu. Tín hiệu tạm dừng hoặc vô hiệu hóa được đếm riêng. Chỉ khi tất cả tín hiệu đang thu đều Good mới hiển thị 100%. Ví dụ 447/450 là 99,33% và 897/900 là 99,67%. Khi số lần đọc vẫn tăng nhưng chất lượng Bad, kiểm tra trạng thái từng nguồn tại Signals.
- **Data quality**: đọc phân bố chất lượng cùng thời gian mẫu; **View signals** mở danh mục. **Data growth & storage**: trên source có sửa Overview, `Retained raw points` chỉ đếm tín hiệu operational của tenant; `Average raw points / day` không đo tốc độ tăng đĩa. `Tenant historian DB` đo đĩa gồm WAL; `Metadata DB` đo toàn database PostgreSQL. `GiB` dùng cơ số 1.024; `History snapshot` là thời điểm đo riêng với Refresh trang; quá 5 phút thì báo đang hiển thị lần đo thành công gần nhất. Tổng được cộng theo byte trước khi làm tròn; các thành phần và tổng hiển thị cùng độ chính xác. Nếu mở trang mà số liệu chưa tải, có thể thử **Refresh**. Dữ liệu không đo được hiển thị dấu gạch, không phải số 0. `Recording outbox` không phải hàng chờ Edge. Nếu cài bộ cài trước đợt rebuild, nhãn trên trang có thể khác hướng dẫn này. **Recent activity / Open hierarchy** dẫn tới cây; **Reliability & faults** tóm tắt disconnect, recoveries, failed writes và degraded connections theo cửa sổ thời gian.

## Tài sản và đồ thị

1. Vào **Asset Hierarchy**; **Filter by name or code** lọc cây. **Expand all / Collapse all** mở hoặc thu các nhánh. Chọn Site hoặc cha phù hợp rồi **Add resource**, nhập loại, tên và mã theo quy tắc [cây tài sản](README.md#2-cây-tài-sản); dùng tên mẫu như `Nhà máy A / Khu Đóng gói / Line 01 / Máy 01`. Sau khi lưu, đối chiếu đường dẫn, Site và danh sách con.
2. Phím mũi tên di chuyển/mở nhánh; **Home/End** nhảy đầu/cuối, `*` mở cấp đang chọn, gõ chữ để tìm nhanh theo tên; **F2** sửa, **Insert** thêm con, **Delete** mở xác nhận archive. Không bấm xác nhận archive để chỉ dọn cây; kiểm liên kết và tín hiệu trước. Các thao tác phụ thuộc quyền và loại nút.
3. **Sub-units** xem con trực tiếp, **Signals** xem tín hiệu của nút; **Open in Signals** chuyển sang danh mục phù hợp. **Details / Location / Change history** xem thuộc tính, vị trí và thay đổi. **Edit** mở sửa nút, **Add data** mở wizard với mục tiêu, **View in Knowledge Graph** mở đồ thị theo tài sản. Menu **More** trên toolbar có **Import from MQTT topics…** (xem trước cây và mapping trước khi lưu) và **Reload model** (đọc lại mô hình). Không nhầm với **More** ở tài sản đang chọn. **Attach Edge** chỉ hiện khi có quyền quản lý fleet; ghép đúng Edge và cha, không sửa bản sao từ Center như tài nguyên gốc.
4. **Knowledge Graph**: **Find a resource…** tìm nút, breadcrumb đọc phạm vi. `contains` biểu thị cấu trúc chứa, `has data` biểu thị gắn dữ liệu. Các điều khiển phóng to, thu nhỏ và fit thay góc nhìn; **Reset layout** bố trí lại vị trí nhìn, không đổi cha trong cây. Nút interactivity khóa/mở tương tác canvas; minimap giúp định vị. Sửa dữ liệu ở màn hình sở hữu thay vì sửa qua đồ thị.

## Kết nối, thu thập và tín hiệu

1. **Data Connections**: **Total / Connected / Idle / Needs attention / Paused** lọc theo trạng thái; dùng tìm kiếm và hộp giao thức để giảm phạm vi. Đọc các cột Name & Protocol, Endpoint, Collector site, Signals, Last data, Status. Kết nối online không đảm bảo giá trị đã được map hoặc ghi vào historian.
2. **New connection**: chọn Site mà Collector phục vụ, giao thức, endpoint và kiểm tra quyền kết nối. [Bảng giao thức, địa chỉ và đọc mẫu](README.md#3-kết-nối-và-tín-hiệu) là phần bắt buộc đọc trước khi lưu. **Test connection** thử riêng dòng, **Test all shown** thử các dòng đang hiển thị: cả hai có thể gọi nguồn bên ngoài, chỉ dùng với endpoint được phép. **Add data from this** đưa connection vào wizard; **Edit** đổi cấu hình; **Pause…** dừng thu có chủ đích; **Archive** đưa kết nối khỏi vận hành thường ngày, không dùng như cách gỡ cảnh báo. Kiểm số signal/Job trước khi thay đổi.
3. **Add Data – Target**: tìm theo tên hoặc code, **Expand all / Collapse all**, chọn tài sản rồi **Next: Select source**. **Source**: chỉ thấy Connection cùng Site; **New connection** tạo nguồn nếu cần, **Back** về Target, **Next: Source address** cần nguồn hợp lệ. Chọn Job hiện có hay Job mới đúng mục đích; dùng **Cancel** khi không muốn tạo thêm cấu hình. Nếu đã lưu Connection trong dialog riêng, Cancel wizard không hoàn tác việc đã lưu đó.
4. **Address** đặt thông số đọc theo giao thức, chu kỳ/timeout nếu có. Preview đọc mẫu để kiểm địa chỉ và kiểu; với SQL chỉ dùng lệnh/query đọc được phép và đúng quy tắc Snapshot. **Fields** xác nhận đường dẫn, key, kiểu và đơn vị, dùng **Configure Address**, Browse hoặc Quick-Parse khi giao thức hỗ trợ. **Review** đối chiếu đích, nguồn, mapping và lỗi. **Start collecting** ghi cấu hình và bắt đầu thu; nếu thấy **Start collecting anyway**, chỉ dùng có chủ đích vì có thể tạo signal ở trạng thái Bad/No data. Không coi bỏ qua test là sửa lỗi.
5. **Signals**: **Table / Live** đổi cách xem; **Refresh** đọc lại, **Add data** mở wizard. Lọc bằng cây **Hierarchy / All**, search tên/key, **All Resources / All Connections**, loại và chất lượng. Đọc `stale`, `paused`, `no data`, `disabled` riêng với `bad`; so timestamp nguồn và thời điểm nhận trước khi kết luận. Checkbox chọn dòng; **Export CSV** tạo bản sao dữ liệu theo màn hình, xử lý theo quyền dữ liệu, không dùng để gửi nội dung nhà máy ra ngoài. Nếu tên hiển thị bị rút gọn trong bảng, rê chuột lên tên hoặc mở dòng để đọc đầy đủ. Trên màn hình hẹp, cuộn trong phần chi tiết. **Edit signal** ở Edge cho đổi tên hiển thị và giữ nguyên key. [Tra thêm Job và Signal Inspector](README.md#3-kết-nối-và-tín-hiệu).

## Chọn bố cục danh mục

Dùng **List** để so sánh nhiều mục theo hàng hoặc **Grid** để xem từng thẻ. Nút đang chọn được tô nền. **Data Models**, **Connections** và **Edge Instances** mở ở dạng danh sách lần đầu. Tab **Dashboards** trong **Dashboard** mở ở dạng lưới. Trình duyệt nhớ riêng lựa chọn của từng danh mục trên máy chủ hiện tại khi cho phép lưu tùy chọn. Việc chuyển bố cục giữ nguyên bộ lọc và trang đang xem, không thay đổi quyền truy cập.

Quản trị viên có thể **Pause** một Model thuộc máy hiện tại rồi chọn **Archive…** và xác nhận **Archive model**. Khi còn nơi tham chiếu, hãy kiểm tra thông báo và xử lý trước. Thao tác này bỏ Model khỏi danh mục đang dùng, xóa trạng thái mới nhất và không có nút hoàn tác. Hệ thống có thể dọn dữ liệu lưu trữ theo thời hạn cấu hình, mặc định 30 ngày. Nút **Delete** chỉ xuất hiện khi được cấp quyền xóa vĩnh viễn.

Trong **Data Models**, thẻ hiển thị bản xem trước dữ liệu của Model. Mở Model để xem nội dung và mẫu gần đây. Bấm **Description** để đọc mô tả đầy đủ. Khi tên tài sản quá dài hoặc có nhiều tài sản, bấm vào số lượng **resources** trong bảng hoặc ở đầu trang chi tiết để xem danh sách. Có thể dùng Enter hoặc Space. Mục **Fields** ban đầu thu gọn. Bấm **Show mappings and rules** hoặc dùng phím Enter hay Space khi đang chọn tiêu đề để xem các trường, quy tắc, hàm và phép tính. Bấm lại để thu gọn. Các thông báo lỗi ở phần dữ liệu trực tiếp vẫn hiển thị khi thu gọn.

## Model, lịch sử và dashboard

- **Data Models**: **Create model** mở Designer; tìm theo tên/mô tả/tài sản, lọc **All resources**, **Running/Paused** và dùng **Reload**. **Select all shown models** chọn theo danh sách đang lọc, không phải toàn hệ thống. Mở từng model để xem body, trạng thái và ngữ cảnh; menu **Edit**, **Duplicate…**, **Duplicate to resources…**, **Pause**, **Delete…** áp dụng đúng model đã chọn. Khi nhân sang tài sản khác, đối chiếu tham chiếu từng field/rule trước khi dùng kết quả. [Quy trình Basics → Body → Rule → Review và Live body](README.md#4-data-models-và-rules).
- **Storage Management** mở **TDengine → Recording**. **User databases** liệt kê các kho người dùng. Mở **Operational History** để xem kho hệ thống chỉ đọc, thời gian giữ dữ liệu và chính sách Raw của bản cài. **PostgreSQL** vẫn chỉ đọc.
- Từ **Objects table**, chọn **View details** để mở đúng đối tượng. Liên kết cũ dạng `/historian/catalog/:id` chuyển sang `/historian/storage/object/:objectId`, giữ bộ lọc trên URL và phần sau dấu `#`. Khi chuyển đối tượng, trang mở lại **Overview**.
- **Local Raw** hiển thị chính sách từng Signal tại máy sở hữu. Khi thêm Signal, giữ **Inherit Raw operational history** để dùng chính sách chung mà không cần tự thiết kế database. Tắt Raw chỉ ngừng ghi Raw mới của Signal đó. Dữ liệu cũ còn trong thời gian lưu và các luồng Live, Model, Managed vẫn độc lập.
- **Managed** liệt kê từng cột đã liên kết. Dùng **Create** tạo database, supertable và subtable, chọn Signal trực tiếp hoặc field của Model. Kiểm tra loại dữ liệu và chu kỳ trước khi chọn **Start recording after creation**. **Raw + Managed configured** nghĩa là hai đường ghi cùng bật. Kiểm tra thời gian giữ của từng kho trước khi thay đổi.
- **Enabled** xác nhận cấu hình. Mở **Check samples** để đọc mẫu của đúng cột trong 15 phút vừa qua. Nếu chưa có dòng, xem chu kỳ, chế độ ghi khi thay đổi và thời gian trong **Historian**. Xác nhận ghi của bảng có thể thuộc cột khác. Dùng **View errors** để kiểm tra lỗi ghi.
- **Topology** và **Objects table** ưu tiên database người dùng. **Show system storage** mở thêm phần hệ thống. Tìm kiếm trong Objects table bao gồm cả đối tượng hệ thống. Dùng **Lineage** để xem phụ thuộc trước khi sửa. [Tạo thiết kế, binding và recording](README.md#5-storage-và-historian).
- Khi chọn **Stored** theo Signal có một đích ghi trực tiếp, Historian đọc đúng cột đã liên kết. Nếu có nhiều đích, chọn bảng và cột cụ thể. Trường Model ánh xạ tới Signal có thể xuất hiện trong danh sách gợi ý. Kiểm tra riêng trạng thái mất kết nối, khoảng trống và quyền chia sẻ. Với dashboard, dùng hai biểu đồ để so sánh cùng một nguồn ở **History mode** khác nhau. Chế độ **Recorded** chỉ cập nhật từ kết quả truy vấn lịch sử, kể cả khi bảng đang rỗng.
- **Quyền Dashboard**. Người chỉ có quyền đọc có thể xem bản đã phát và xuất JSON. Mở trực tiếp URL Studio đưa người đọc về trang xem. Nếu chưa phát, trang này giải thích cần người có quyền biên tập phát trước. Tạo mới, nhập, sửa, nhân bản, lưu mẫu, đổi mẫu và xóa cần `dashboard.write`. Máy chủ kiểm tra quyền với từng yêu cầu.
- **Sửa một panel**. Khi đang xem dashboard cục bộ, người có quyền `dashboard.write` chọn **⋮ → Edit panel**. Xem trước, chỉnh tiêu đề, nguồn hoặc kiểu hiển thị và chọn **Save draft**. **Cancel → Discard changes** bỏ phần vừa sửa. Cửa sổ đọc bản nháp mới nhất. Nếu có xung đột phiên bản, mở lại để kiểm tra. **Review in Studio** cho phép rà soát toàn bộ bản nháp trước khi **Publish**. Bản đang phát giữ nguyên tới lúc đó. Chức năng này ẩn ở kiosk và bản sao chỉ đọc từ Edge.
- **Historian**: chọn tối đa tám series bằng cây/tìm kiếm; **Reload source list** cập nhật danh sách nguồn. **Raw** xem giá trị thô trong thời hạn nguồn còn giữ; **Stored** xem điểm đã ghi theo policy; **Reconstructed** dựng dòng thời gian từ điểm đã ghi, không tạo lại mẫu đã mất. **What is the difference?** mở giải thích. Chọn `5m`, `15m`, `1h`, `6h`, `24h`, `7d`, `30d` hoặc **Custom**; **Follow live / Refresh** có thể bị khóa khi điều kiện chưa đủ. **Views** tìm cấu hình đã lưu, **Save view…** lưu cấu hình (không lưu bản sao các mẫu), **Copy link** sao chép liên kết, **Export** xuất theo phạm vi; liên kết không cấp thêm quyền cho người nhận.
- Khi truy vấn có bộ lọc chất lượng cụ thể, Historian trả từng trang mẫu thô cho cả nguồn tại chỗ và bản sao. Một trang chưa có mẫu phù hợp vẫn có thể còn trang sau. Khi thấy **Partial**, thu hẹp khoảng giờ trước khi kết luận về Last hoặc Average. Nếu không lọc, điểm gộp chỉ đại diện cho các mẫu đủ điều kiện tính, còn bản xuất thô có thể kết thúc bằng một mẫu lỗi hoặc trống.
- **First và Last** của chuỗi số có gộp theo khoảng dùng cùng quy tắc khi xem từng mẫu và khi gộp. Với bộ lọc **All**, bảng có chất lượng chỉ nhận giá trị khác rỗng thuộc GOOD hoặc UNCERTAIN. Bảng không có cột chất lượng dùng giá trị khác rỗng. Số 0 vẫn là một giá trị. Ví dụ, sau 10 và 90 đạt chất lượng, có thêm 900 BAD thì Last vẫn là 90. Chọn riêng BAD để tra mẫu 900 và xem thời gian của nó. Mẫu gốc và CSV vẫn giữ thông tin lỗi. Nếu không có mẫu đủ điều kiện, Last để trống. Số lượng và trung bình của dữ liệu thô vẫn tính theo tập mẫu thô nên có thể khác kết quả gộp.
- **Dynamic Collection**. Với phép tính theo khoảng, chân thẻ cho biết phép tính và khoảng thời gian. Viền cảnh báo dùng trạng thái của các dòng đang hiển thị. Ở chế độ **Latest**, thẻ nhiều dòng ghi tuổi mẫu cũ nhất khi mọi dòng đều có thời điểm.
- **Sparkline Matrix**. Giá trị **Last in range**, thời điểm bên dưới và **Last sample quality** cùng mô tả mẫu cuối đủ điều kiện trong khoảng đang xem. Dấu gạch ở cột chất lượng nghĩa là nguồn không cung cấp thông tin này. Khi xem lại lịch sử, trạng thái hiện tại của thiết bị có thể khác.
- **Readings, Good, Gaps và Time coverage**. Good đo tỷ lệ mẫu có chất lượng tốt trong số mẫu có thông tin chất lượng. Time coverage đo phần thời gian ngoài các khoảng trống vượt ngưỡng Threshold. Ví dụ khi ngưỡng là 12 giây và Longest silence là 7,31 giây, độ phủ vẫn có thể đạt 100% dù thiếu lượt đọc. So cả số mẫu và khoảng im lặng dài nhất, kể cả hai biên cửa sổ. Cửa sổ lịch sử trống có một gap. Với nguồn chỉ nhận snapshot chưa có lịch sử hoặc trang bị cắt, bảng không kết luận độ phủ. Khi gộp theo bucket, ngưỡng là độ rộng bucket và không suy ra khoảng im lặng của mẫu thô.
- **Dashboards**: **Dashboards / Templates** đổi danh sách; dùng tìm kiếm, lọc Draft/Published/Unpublished changes, **Sort** theo cập nhật/tên, **Reload** đọc lại. **Import** đọc gói dashboard, xem lại nguồn và danh tính tài nguyên trước khi lưu. **New dashboard** chọn loại bố cục hoặc template. [Quy trình dựng, xem trước, kiểm và xuất bản](README.md#6-dashboard-và-studio).
- **Dashboard view**: **All dashboards** về danh sách, **Kiosk** dành cho màn hình hiển thị, **Edit** sang Studio theo quyền. **Dashboard time range** và **History refresh** điều khiển truy vấn lịch sử; giá trị live vẫn theo cập nhật đến. **Refresh now** yêu cầu tải lại. Data thiếu có thể do phạm vi, binding, recording hoặc thời gian, không nhất thiết do widget.
- **Studio**: **Rename** sửa tiêu đề draft; **Undo / Redo** lùi/tiến thay đổi khi có lịch sử. **Zoom fit / Hide grid** đổi cách nhìn canvas. Tab **Widgets** thêm Values/Status/Trends/Comparison/Distribution; **Symbols / Import symbol** dùng PNG hoặc SVG tĩnh; **Shapes** có Rectangle, Rounded Box, Ellipse, Decision Diamond, Annotation line, Annotation arrow, Text Label; **Layers** chọn đối tượng theo lớp. **Data** yêu cầu chọn widget rồi chọn Collector hoặc Models và kiểu dữ liệu. **Variables / Add variable** khai báo lựa chọn dùng lại trong dashboard; **Settings** chỉnh mô tả/theme. Dùng **Preview**, **Validate** trước **Save** draft; **Publish** mới đưa revision cho người xem. **Save as template** tạo mẫu sử dụng lại, không thay revision xuất bản. Đọc trạng thái Draft, Published và Saved trước khi thoát; **More actions** phụ thuộc loại dashboard và quyền.

### Khi một giá trị đang cập nhật nhưng biểu đồ lại trống

- Mở **Actions → Ad Hoc Trend** trên bảng có dữ liệu theo thời gian. Đổi khoảng thời gian và kiểm nhãn của từng chuỗi. **Latest fresh** chỉ mô tả giá trị mới nhất. Model chưa bật ghi có thể chỉ còn một phần mẫu gần đây. Khi thiếu bằng chứng về chất lượng, nét đứt của mẫu số chưa xác minh giúp nhận diện xu hướng. Không dùng các điểm đó để tính thống kê GOOD hoặc chênh lệch giữa hai con trỏ.
- Chọn **Review raw samples** để khóa khoảng thời gian. Dùng **First → A** và **Last → B**, hoặc chọn điểm trong chuỗi. Dấu gạch nghĩa là không có mẫu GOOD trùng mốc. Nếu chưa xuất được CSV, đọc lý do, thu hẹp khoảng và kiểm từng nguồn. Không tự thay mẫu thiếu bằng số 0.
- Khi xuất ở **Historian**, **Cancel** ngắt yêu cầu đang chạy. Nếu máy chủ đã hoàn tất trước lúc nhận lệnh ngắt, tệp có thể đã được tạo. Kiểm thẻ **Exports** trước khi làm lại. Mỗi lần thử lại tạo kết quả riêng. Không dùng tệp thiếu dữ liệu để chốt ca.
- Trong **Studio**, một sơ đồ tĩnh có thể hợp lệ ngay cả khi chưa nhận dữ liệu. Nếu **Validate** báo chưa nối nguồn, chọn ký hiệu, mở **Live data**, bấm **+ Source**, chọn tín hiệu hoặc trường Model rồi kiểm số đo, thời gian và chất lượng ở **Preview**.

### Khi chưa xác nhận được thao tác lưu

Nếu Studio hoặc trình sửa panel hiện **Save unconfirmed**, giữ nguyên tab đang sửa. Mở bản nháp ở tab khác để kiểm tra nội dung mới nhất. Nếu vừa Publish, kiểm tra thêm lịch sử phiên bản. Mất kết nối khi nhận phản hồi có thể xảy ra sau khi máy chủ đã ghi. Không nhấn lưu liên tục. Nếu phiên bản thay đổi, đối chiếu hai bản trước khi nhập lại phần còn thiếu.

### Mang bản nháp sang một nhà máy khác

1. Mở menu dashboard và chọn **Export for another site**. Tệp `roles.json` giữ bố cục, ảnh riêng và nhãn. Các Signal và Model field trực tiếp chuyển thành vai trò dùng chung theo nguồn. Biến tài sản mất giá trị mặc định. Kiểm tra nhãn và liên kết cố định trước khi chia sẻ tệp vì chúng có thể chứa tên nhà máy.
2. Tại ứng dụng đích chọn **Import** và mở tệp. Chọn **This installation** để ghép nguồn cục bộ hoặc chọn đúng Edge ở Center. Bảng kết quả chỉ ghép khi mã tài sản, loại nguồn, key hoặc model và đường dẫn field, kiểu dữ liệu, đơn vị đều khớp duy nhất. Trường hợp thiếu mã máy, mất quyền, nhiều ứng viên hoặc hai vai trò cùng trỏ tới một đích sẽ để trống.
3. Nếu hai site đặt tiền tố khác nhau, nhập **Replace prefix** và **With prefix**. Ví dụ, để bỏ `s7_` khi chuyển giữa các cơ sở, điền `s7_` ở ô đầu và để trống ô sau. Có thể nhập danh sách `s7_, mc_`. Nếu nhiều tiền tố cùng khớp, chỉ tiền tố dài nhất được thay một lần. Dòng lệch đơn vị hoặc kiểu dữ liệu vẫn không được ghép. Không tự sửa tên Signal tại nguồn hoặc đích. Đổi nơi nhận sẽ xóa quy tắc này. Xem từng dòng **Matched**, **Unresolved**, **Ambiguous**. Chỉ đánh dấu xác nhận khi đồng ý dùng các kết quả này. Nếu danh mục thay đổi, cần xem lại. Phần xem trước đếm riêng đối tượng canvas và widget. **Import** tạo bản nháp mới. Khi một nguồn chưa gán được dùng nhiều lần, kết quả nhóm theo tên máy, khóa đích và mã nguồn trong mẫu. Dấu × cho biết số lần xuất hiện. **Validate** trong Studio vẫn chỉ từng vị trí cần sửa. Mở Studio để gán lại các nguồn còn thiếu, chọn giá trị biến và kiểm tra các liên kết cố định trước khi publish.
4. **Export JSON** thông thường vẫn dùng ID gốc và phù hợp khi lưu dự phòng tại cùng một ứng dụng. Việc chuyển bản nháp qua tệp không gửi cấu hình xuống Edge.

### Thêm liên tiếp nhiều nguồn cho dashboard

Trong **Data**, chọn widget rồi tìm theo tên, mã máy, đường dẫn tài sản, Edge, đơn vị, chất lượng hoặc nhãn đã đặt cho binding. Có thể nhập nhiều từ, chẳng hạn “KF-301 good”, hoặc tìm tên widget đã dùng nguồn đó. Bộ lọc chất lượng dựa trên thời điểm tải danh mục. Dùng **Reload sources** để cập nhật. Xem nguồn và quyền hiện tại trước khi thêm.

Khi thêm widget có nhiều nguồn như **Latest values**, Studio chọn widget mới và mở **Data**. Tìm một thiết bị, xem danh sách kết quả rồi bấm **Add 10** nếu có 10 nguồn hợp lệ chưa dùng trên máy đó. Số lượng thay đổi theo từ khóa, kiểu giá trị và các nguồn đã thêm. Nếu vượt giới hạn, thu hẹp kết quả. **Undo** gỡ toàn bộ nhóm vừa thêm trong một bước. Widget yêu cầu vai trò cụ thể vẫn cần gán từng nguồn.

Hai tab **Data Collector** và **Data Models** giữ từ khóa riêng trong phiên biên tập. Khi trở lại tab, Studio tra lại ID đã chọn trong danh mục hiện có. Mở **Used in this draft** để xem các widget và đối tượng Canvas trỏ trực tiếp tới nguồn trong bản nháp. Vai trò và biến động chỉ xác định được sau khi chọn ngữ cảnh nên không được tính như liên kết cố định.

### Tìm và dùng ký hiệu trong Studio

Trong Dashboard Studio, chọn **Process Canvas** rồi mở **Symbols**. Danh mục có 96 ký hiệu thuộc 11 nhóm. Tìm theo tên thiết bị, tiếng Việt có hoặc không dấu, hoặc mã dụng cụ như `PT-101`, `FT`, `LSHH`. Thử **Bulk solids** để xem thiết bị vận chuyển và cân, **Steam** để tìm bẫy hơi hoặc **Process** để xem van và dụng cụ. Chọn **All industries** để bỏ bộ lọc. Mã dụng cụ chỉ gợi ý loại biểu tượng. Bạn phải chọn nguồn dữ liệu cho từng thiết bị.

Trên canvas trống đủ rộng có thể chọn **Differential pressure**, **Water transfer** hoặc **Condensate return**. Mỗi sơ đồ tạo một nhóm thay đổi duy nhất trong lịch sử chỉnh sửa. Bấm **Undo** để hoàn tác. Các sơ đồ chỉ minh họa bố cục giám sát. Gắn nguồn trong Inspector, kiểm đơn vị và dữ liệu rồi xem trước. Khi một cổng không còn tồn tại, nối lại đầu bị cảnh báo trước khi xuất bản. Xem thêm [hướng dẫn phân tích và cấu hình bảng](../docs/dashboard-operator.md).

Sơ đồ giữ nguyên nhãn và kiểu nét đã lưu. Ký hiệu ưu tiên tiêu đề động có nội dung, sau đó đến nhãn đã lưu. Nếu cả hai đều trống, ký hiệu dùng tên hiện tại trong thư viện. Khi mở lại bản đã xuất bản, hệ thống lấy hình thiết bị theo mã từ thư viện hiện hành. Sau khi cập nhật thư viện, hãy kiểm tra lại vị trí nối trong **Preview**.

Bấm ngôi sao để ghim. Chọn **Favorites** để dùng lại hoặc **Recently used** để xem tối đa 12 ký hiệu vừa thêm. Các lựa chọn lưu theo tài khoản trong trình duyệt tại từng địa chỉ ứng dụng. Khi trình duyệt chặn lưu cục bộ, lựa chọn chỉ giữ trong lần mở Studio này. Bộ lọc áp dụng cho thư viện chuẩn. Ảnh riêng trong dashboard vẫn thuộc dashboard đó và không tự đổi sang ký hiệu mới.

Bật **Symbol ports** để chọn cổng thiết bị hoặc dùng một trong 16 điểm neo trên hộp bao. Khi thấy **Select a destination port or anchor**, chọn đầu còn lại. Trong Inspector, chọn **Routing** để đổi giữa **Orthogonal** và **Straight**. Dùng **Annotation line** và **Annotation arrow** để chú thích.

Trong **Water transfer**, đường xả bơm ly tâm đi vòng lên cổng trên. Trong **Condensate return**, vòng tròn chia chéo là bẫy hơi, vòng tròn trong khung ngang là kính quan sát và đường chéo gắn chốt ở góc khung là van một chiều lá lật. Đọc nhãn và dữ liệu vận hành để xác định trạng thái thực tế.

Khi đường nối mẫu đứng yên, nét liền mảnh chỉ nhánh lấy áp, nét liền dày chỉ đường công nghệ. Khi hiệu ứng dòng chảy hoạt động, nét đứt chuyển động trên đường nối. Chuyển động không đổi kiểu nét đã lưu và không xác nhận có dòng chảy thực tế. Kiểm tra giá trị và chất lượng nguồn.

Kiểm tra đầu nối sau khi xoay hoặc thay đổi kích thước. Khi nguồn mất dữ liệu, BAD hoặc Stale, ký hiệu dừng chuyển động. Xem chất lượng và thời gian của nguồn trước khi diễn giải số đo. Ký hiệu dùng cho hiển thị và không gửi lệnh về thiết bị.

## Edge, đồng bộ và cập nhật

Xem [vận hành nhiều Edge trên một Center](van-hanh-edge-center.md) để đối chiếu quyền từng thao tác, gỡ và khôi phục tài sản, kiểm tra phạm vi chia sẻ và đọc Dashboard khi gián đoạn.

- **Center Connection**: **Refresh** cập nhật trạng thái; **Rename** sửa tên workspace, không thay installation ID. **Copy TLS fingerprint** sao chép dấu vân tay để xác minh trên Center, không sao chép khóa riêng. Khi **Unpaired**, Edge vẫn thu/lưu độc lập; không coi là lỗi nếu triển khai standalone. [Quy trình ghép cặp và chọn phạm vi](README.md#7-edge-và-center).
- **Backfill Jobs** hiển thị số hàng đã xếp gửi và số đã quét. **No source rows found** nghĩa là nguồn không trả hàng nào. Kiểm tra lại khoảng giờ, thời hạn lưu ở Edge và khoảng thiếu trong Sync Health. **Scan complete** cho biết đã quét xong. Đối chiếu giá trị lưu tại Historian trước khi xác nhận đã bù đủ.
- **Synchronization**: **Policies** xem phạm vi, **Open Center Connection** về màn hình ghép; **Progress** xem Stream Queues và checkpoint Received/Applied/Next Send; **Backfill** yêu cầu chỉ rõ biểu diễn lịch sử và phạm vi nguồn, cân nhắc tải/trùng thời gian; **Sync Health** dùng để chẩn đoán. **Run Sync Now** điều phối gửi dữ liệu theo cấu hình hiện tại, không phải nút xem thử; kiểm đúng peer/phạm vi và quyền trước khi dùng. **Refresh** chỉ đọc lại tiến độ.
- **Software Updates** cho phép quản trị viên kiểm tra và phê duyệt cập nhật trên từng bản cài có Agent. Xem [hướng dẫn và xử lý lỗi](README.md#software-updates). Các chức năng quản trị và tích hợp hiển thị theo quyền. Xem [cách cấp quyền và kiểm tra đầu ra](tich-hop-du-lieu.md).

### Đối chiếu phiên bản trong Software Updates

**Installed version** là bản Agent báo đã cài. Nếu bản ứng dụng đang chạy có mã Git đầy đủ khác với bản này, trang hiển thị thêm phiên bản và mã đang chạy. Nút cài cập nhật bị khóa khi có sai khác. Liên hệ người quản lý bản cài để kiểm tra image và trạng thái Agent. Không chỉnh tệp điều khiển để bỏ qua cảnh báo. Khi mất kết nối, thông tin đã lưu trên màn hình có thể thuộc lần báo cáo trước.

Khi hai mã phiên bản khác nhau, thông tin từ Agent chỉ mô tả bản cài do Agent quản lý. Xem **Running image** để biết mã ứng dụng thực tế.

### Làm việc với nhiều tab

Khi đăng xuất, luồng dữ liệu của cùng phiên sẽ đóng ở lần kiểm tra tiếp theo. Thao tác này có thể để lại số liệu cuối trên màn hình cũ trong giây lát. Đăng nhập lại trước khi dùng số liệu đó. Nếu mất phản hồi khi lưu dashboard, kiểm tra bản nháp và phiên bản đã công bố trước khi lưu lại. Nếu có người khác vừa lưu, đối chiếu thay đổi của họ trước khi sửa tiếp.


## Quản trị, cảnh báo và báo cáo

### Tài khoản và quyền

Trong Administration, mở Users & Roles để xem tài khoản và quyền của từng vai trò cố định. Quản trị viên có thể tạo tài khoản, đổi vai trò, vô hiệu hóa hoặc đặt lại mật khẩu theo các điều khiển được cấp. Kiểm tra vai trò và tài khoản đích trước khi xác nhận. Chỉ dùng kết nối HTTPS khi nhập mật khẩu. Máy chủ kiểm quyền và ghi nhật ký. Đổi vai trò, khóa hoặc đặt lại mật khẩu làm hết hiệu lực phiên cũ của tài khoản đích. Nếu chỉ còn một Administrator hoạt động, máy chủ chặn thao tác khóa hoặc hạ vai trò. Trong Audit Log, tìm `USER_UPDATE_DENIED` và mã `LAST_ADMIN` để đối chiếu người thực hiện và tài khoản đích.

Audit Log hỗ trợ lọc theo thời gian và sự kiện. Chi tiết hiển thị bản tóm tắt giới hạn, tránh đưa mật khẩu, khóa truy cập và nội dung nhạy cảm vào ghi chú. Dùng System Settings để xem múi giờ của installation và thông tin hệ thống. Trong Administration → Health, đối chiếu phiên bản, mã build và thời gian đo. Khi không có bằng chứng, chỉ số hiển thị Unknown. Mức dùng đĩa từ 80% là cảnh báo, từ 95% là nghiêm trọng. Khi tải chẩn đoán, kiểm tra khoảng thời gian và đối chiếu request ID của tệp với sự kiện `SYSTEM_DIAGNOSTICS_DOWNLOADED`. Tệp JSON chỉ chứa metadata và số đo được phép.

### Độ mới của tín hiệu

Trong **Administration → System Health**, thẻ **Signal freshness** đếm tín hiệu cục bộ. Khi Center chỉ nhận dữ liệu từ Edge, số cục bộ có thể bằng 0. Xem thêm **Edge signal freshness** để biết số tín hiệu chia sẻ mà Center có thể đọc. Mỗi nhóm lấy mẫu tối đa 2.000 tín hiệu. Khi có nhãn *limited sample*, số hiển thị chỉ đại diện cho mẫu.

Khi mất liên lạc, giá trị cuối có thể vẫn còn trên màn hình. Kiểm tra trạng thái **STALE** và thời điểm đọc cuối trước khi dùng số liệu. **NO_DATA** nghĩa là chưa có quan sát. Để đối chiếu, mở **Signals**, chọn đúng nhà máy, sau đó xem trạng thái kết nối trong **Edge Instances**.

### Cảnh báo

Alarms hiển thị sự cố đang hoạt động và các sự cố đã hết điều kiện nhưng còn chờ ACK. Mở chi tiết để xem nguồn, chất lượng, thời điểm, diễn biến và ghi chú. ACK ghi người thực hiện và không tự xóa điều kiện cảnh báo. Rules cho phép người có quyền chỉnh quy tắc tại installation sở hữu. Dùng Preview với mẫu thử trước khi lưu và nhập lý do khi thay đổi quy tắc đang có sự cố. Lịch sử giữ thời điểm phát sinh và thời điểm nhận riêng biệt.

Biểu tượng chuông và widget Alarm summary trên Dashboard cùng đếm các sự cố trong phạm vi bạn được xem. Kiểm tra máy phát sinh, ca và trạng thái ACK trong Alarms trước khi xử lý. Khi nguồn bị mất hoặc đổi thế hệ, xem bằng chứng mới trước khi diễn giải giá trị cũ.

Với Signal hoặc Model field, chọn Inspect data để xem nguồn và bằng chứng hiện có. Các nguồn hệ thống và kết nối có thông tin riêng trong chi tiết cảnh báo.

### Báo cáo

Reports gồm thư viện mẫu, báo cáo đã tạo và lịch chạy. Chọn nguồn có lịch sử phù hợp khi cấu hình khối. Nguồn chỉ có giá trị mới nhất không đáp ứng báo cáo lịch sử. Với KPI tỷ lệ, thêm từng cặp tử số rồi mẫu số, theo thứ tự công suất và sản lượng của từng nhà máy. Kiểm tra đơn vị và chọn tích phân hoặc chênh lệch bộ đếm. Hệ thống chia tổng tử số cho tổng mẫu số trên thời gian có bằng chứng chung. Không dùng lại cùng một nguồn trong nhiều cặp. Preview dùng dữ liệu mẫu và không tạo tệp báo cáo. Mở Generated Reports để kiểm tra trạng thái, độ bao phủ, lỗi và tải PDF hoặc CSV khi tệp sẵn có và tài khoản có quyền. Lịch chạy và ca sản xuất dùng múi giờ đã chọn. Xem ba kỳ tiếp theo trước khi lưu. Nếu máy nghỉ, chọn bỏ qua hoặc bù một kỳ. Xem Audit Log để kiểm tra lý do. Nếu nhận `REPORT_STORAGE_CRITICAL`, kiểm tra dung lượng và giải phóng chỗ trước khi tạo lại báo cáo. Hệ thống không xóa telemetry để nhường chỗ cho báo cáo.

### Đo thời gian hiển thị trong đợt thử

Browser timing capture trong System Settings chỉ dùng khi được phép thử nghiệm và máy chủ đã bật live trace. Chọn các Signal cần đo, bắt đầu phiên rồi mở Signals trong cùng tab. T6 ghi thời điểm trình duyệt nhận frame và T7 ghi lúc ô DOM cập nhật. Đây là thời điểm cập nhật DOM, chưa xác nhận thời điểm pixel xuất hiện. Phiên tự hết hạn, có thể gia hạn trong giới hạn tối đa của đợt thử. Dừng và xuất metadata sau khi đo. Phiên không lưu giá trị nghiệp vụ. Xem runbook edge-center-acceptance để đối chiếu digest và kiểm tra mất mẫu.


### Chọn nguồn và kiểm tra một giá trị

Trong **Browse source catalog**, gõ tên Edge, khu vực, máy hoặc trường. Ví dụ, `dong bac nhiet do` tìm được “Đông Bắc” và “Nhiệt độ”. Đọc cả tên origin và đường dẫn thiết bị trước khi chọn hai điểm cùng tên. Dùng bộ lọc kiểu dữ liệu, giao thức, chất lượng hoặc lịch sử khi cần. **Next page** tải thêm một trang. Trong đợt gán nhiều nguồn cho widget, **Select this page** chọn các dòng trên trang đang mở; **Select all matching** đọc hết kết quả cùng bộ lọc và giữ nguyên lựa chọn cũ nếu vượt giới hạn. Nút **Choose** kiểm lại ID, phiên bản, kiểu và đơn vị trên máy chủ. Nếu nguồn thay đổi hoặc bị thu hồi, hãy tải lại và chọn lại trong phạm vi hiện tại.

Mở **Data Inspector** ở bảng Signals, **ƒx · Calculation** sau khi mở bảng Fields của Data Models, hoặc **Inspect** ở picker hay Dashboard. **History** đọc tối đa 100 mẫu trong giờ vừa qua từ Historian theo quyền hiện tại. **Diagnostics** hiển thị thời gian thu, thời gian nhận và độ trễ khi máy chủ có bằng chứng. **Functions** sau khi mở bảng Fields lấy danh mục hàm từ máy chủ đang phục vụ.

Trong **Calculation**, kiểm tra evaluation ID và revision. Với Model tổng hợp nhiều Edge, bảng input và biểu thức thay số dùng các giá trị evaluator đã lưu cùng kết quả. Ngày giờ thu và trạng thái giải thích vì sao một input thiếu. Khi chỉ giữ output hoặc quyền nguồn đã thay đổi, drawer giới hạn phần bằng chứng tương ứng.

**Knowledge Graph** mở sẵn cây tài sản theo quyền. Các nhánh nằm theo hàng, mỗi cấp tài sản ở một cột. Với cây lớn, dùng bản đồ nhỏ để di chuyển hoặc **Fit the graph** để xem toàn cảnh. Kéo thả để đổi chỗ trên màn hình. **Reset layout** đưa các nút về vị trí tự động. Bấm **Signals** trên Zone, Line, Machine hoặc bất kỳ tài sản có tín hiệu để mở nhóm và đọc giá trị. Bấm lại để thu gọn. Từ chi tiết **Signals**, chọn **View in graph** để tới đúng tài sản và xem tín hiệu được tô sáng ở đầu danh sách. Tìm thiết bị rồi nhấn Enter để định vị, chọn **Focus here** để thu hẹp phạm vi và **Back** để trở lại. Dùng **Source details** và **Diagnostics** trong **Overview** của Data Inspector để kiểm nguồn và độ trễ.

Trong **Alarms & Events**, mở **Alarm History** từ **Active Alarms**. Quy tắc ở **Alarm Rules**. Trong **Reports**, tài khoản có quyền lập lịch mở **Schedules** từ **Report Library**. Các tệp đã tạo nằm ở **Generated Reports**. Khi tải PDF hoặc CSV, máy chủ kiểm lại quyền và phiên sau khi đọc tệp.

## Data Analyst

Nhóm **Data Analyst** ở cuối thanh bên giữ lại hai mục **Analysis Workspace** và **Advanced Trends**. Nhãn **Coming soon** cho biết đây là màn hình giới thiệu. Hai mục này chưa chạy phân tích hoặc ghi cấu hình. Chọn **Open Historian** để xem và so sánh dữ liệu lịch sử hiện có.
