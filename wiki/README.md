# FactoriX IIoT — Hướng dẫn sử dụng

Tài liệu dành cho người bắt đầu với một hệ thống chưa có dữ liệu. Bạn cần một nguồn máy chạy Collector được phép đọc như thiết bị thử hoặc bộ mô phỏng. Tên và số liệu trong ảnh chỉ minh họa. Hãy chọn cấu trúc tài sản, cách đặt mã, đơn vị và chu kỳ phù hợp với quy trình của bạn.

Xem [tạo và kiểm Data Model](data-models.md), [giám sát bằng Dashboard](thao-tac-web-console.md#tìm-và-dùng-ký-hiệu-trong-studio) và [xuất dữ liệu](outputs.md). Các tính năng trên nhánh phát triển có thể mới hơn bản đóng gói.

Bắt đầu theo quy trình bên dưới; xem [sổ tay thao tác từng màn hình](thao-tac-web-console.md) để tra nút, menu, phím tắt, bộ lọc và trạng thái. Khi cấu hình hoặc sửa lỗi, xem [biểu mẫu, kiểm tra và xác nhận](cau-hinh-va-van-hanh.md).

**Bộ cài:** tải [Demo Preview mới nhất đã phát hành](https://github.com/dangtai111325/factoriX/releases/latest) từ Releases của repo FactoriX. Kiểm tra SHA-256 trước khi giải nén; các tệp GitHub tự tạo tên Source code không phải bộ cài. Xem phạm vi nghiệm thu tại [trang chính](../README.md#tải-bộ-cài--demo-preview).

## Bắt đầu với 1.1.2

1. Đối chiếu phiên bản, checksum và hệ điều hành theo [hướng dẫn cài](#online-install). Nếu máy đang dùng 1.0.0, giữ lại bộ cài cũ. Agent từ chối bản cập nhật khác schema. Không gắn trực tiếp dữ liệu cũ vào một lần cài mới.
2. Chọn vai trò mỗi máy và làm theo [quy trình ghép Edge với Center](#7-edge-và-center). Kiểm tra chất lượng tín hiệu tại Edge, quyền đồng bộ và nguồn hiển thị trên Center trước khi tạo báo cáo.
3. Trong [Web Console](thao-tac-web-console.md), mở **Signals**, chọn điểm rồi bấm **View in graph**. Kiểm tra cả nhãn nguồn và tài sản nếu hai nhà máy dùng cùng tên tín hiệu. Trên Center, vào **System Health** để kiểm tra riêng dữ liệu nhận từ Edge.
4. Để cấp dữ liệu ra bên ngoài, đọc [hướng dẫn tích hợp](tich-hop-du-lieu.md). Xác minh bằng dữ liệu thử và thu hồi quyền thử khi đã xong.

## Mục lục

- [Đọc dữ liệu, cấp quyền ứng dụng, chuyển sự kiện và đối soát báo cáo](tich-hop-du-lieu.md)
- [Outputs · Gửi dữ liệu tới MES, ERP và WMS, thử payload và chống ghi trùng](outputs.md)

- [0. Quickstart từ hệ thống trống](#0-quickstart-từ-hệ-thống-trống)
- [1. Kiến trúc và Overview](#1-kiến-trúc-và-overview)
- [2. Cây tài sản](#2-cây-tài-sản)
- [3. Kết nối và tín hiệu](#3-kết-nối-và-tín-hiệu)
- [4. Data Models và Rules](#4-data-models-và-rules)
- [5. Storage và Historian](#5-storage-và-historian)
- [6. Dashboard và Studio](#6-dashboard-và-studio)
- [7. Edge và Center](#7-edge-và-center)
- [8. Vận hành và xử lý sự cố](#8-vận-hành-và-xử-lý-sự-cố)
- [9. Cài đặt lần đầu bằng bộ cài online](#9-cài-đặt-lần-đầu-bằng-bộ-cài-online)
- [10. Manager: vận hành, dung lượng và gỡ cài đặt](#10-manager-vận-hành-dung-lượng-và-gỡ-cài-đặt)
- [11. Build lại bộ cài online sau khi sửa ứng dụng](#11-build-lại-bộ-cài-online-sau-khi-sửa-ứng-dụng)

## 0. Quickstart từ hệ thống trống

### Bước 1 — Deploy và đăng nhập

**Mục đích:** Có Web Console và tài khoản quản trị đầu tiên. **Thao tác:** Kiểm checksum và cài theo [hướng dẫn cài đặt online](#online-install). Trong Setup hoặc FactoriX Manager, chọn đúng instance và bấm **Continue setup** để mở thiết lập. Dùng địa chỉ local hoặc HTTPS đã xác minh; chọn **Edge** hoặc **Center**, tạo quản trị viên và đăng nhập. Gói demo hiện hành không yêu cầu nhập Setup code trong luồng Manager. **Kết quả:** Mở được `Overview`; chưa có dữ liệu nghiệp vụ là bình thường. Nếu hệ thống đã được cài, dùng URL và tài khoản do người quản trị cấp, không cài lần nữa.

![Login của Web Console](images/01-login-page.png)

*01 — Màn hình đăng nhập sau khi đã tạo tài khoản; không phải form `Initial setup`.*

![Overview sau khi đã cấu hình dữ liệu](images/02-overview-home.png)

*02 — `Overview` minh họa trên hệ đã thu thập; hệ trống không có các số liệu mẫu này.*

### Bước 2 — Tạo cây tài sản

**Mục đích:** Có máy đích để gắn tín hiệu. **Thao tác:** Vào `Asset Model` → `Asset Hierarchy`; dùng `Add resource` để tạo từng cấp từ trên xuống. Chọn cha, loại tài sản, tên và mã phù hợp rồi lưu. Xem [cây tài sản](#2-cây-tài-sản) để chọn cấp và kiểm tra đường dẫn. **Kết quả:** Tìm được máy của bạn dưới đúng Site và dây chuyền.

![Cây tài sản mẫu](images/03-hierarchy-main.png)

*03 — `Asset Hierarchy` với cây tài sản minh họa đã tạo.*

![Biểu mẫu Add resource](images/04-hierarchy-add-resource.png)

*04 — Form `Add resource`, dùng để thêm một nút vào cây.*

### Bước 3 — Tạo Connection và thêm tín hiệu

**Mục đích:** Nhận giá trị đầu tiên từ nguồn. **Thao tác:** Vào `Data Collector` → `Connections` → `New connection`. Chọn Site, giao thức và địa chỉ nguồn; lưu kết nối, sau đó mở `Add Data`. Đi đủ [năm bước của wizard](#3-kết-nối-và-tín-hiệu), kiểm tra mẫu và mapping trước khi chọn `Start collecting`. **Kết quả:** Thấy tín hiệu trong `Signals` với giá trị, thời gian và chất lượng phù hợp; nếu chưa có, kiểm tra tình trạng Collector và nguồn trước khi tiếp tục.

### Bước 4 — Tạo Data Model và Rule

**Mục đích:** Biến tín hiệu thành một trường có ý nghĩa với vận hành. **Thao tác:** Trong `Data Models`, tạo model, chọn tài sản ở `Basics`, thêm field ở `Body`, mở Rule Editor và dùng gợi ý `$` để chọn tín hiệu ở bước 3. Review và lưu. **Kết quả:** **`Live body`** hiện field và giá trị thực tế; [chương Data Models](#4-data-models-và-rules) giải thích cách kiểm tra chất lượng và tham chiếu.

### Bước 5 — Ghi dữ liệu và xem lịch sử

**Mục đích:** Phân biệt lịch sử đọc thô với lịch sử ghi theo quy tắc. **Thao tác:** Mở `Historian` → chế độ `Raw`, chọn tín hiệu ở bước 3 và khung giờ đã thu. Muốn lưu một field model theo chính sách riêng, vào `Storage Management` → `TDengine` → `Create`, thiết lập bảng và binding như [hướng dẫn lưu trữ](#5-storage-và-historian); phát sinh dữ liệu mới rồi kiểm tra `Stored`. **Kết quả:** Thấy đường trend thô; bản ghi cấu trúc chỉ xuất hiện khi recording thực sự chạy và thỏa điều kiện ghi.

### Bước 6 — Dựng dashboard đầu tiên

**Mục đích:** Có màn hình giám sát dùng dữ liệu của chính bạn. **Thao tác:** Vào `Dashboard` → `New dashboard` → `Blank grid dashboard`, thêm `Value` và `Time series`, gán nguồn trong `Data`. `Preview` với khoảng thời gian có dữ liệu, `Validate`, `Save`, rồi `Publish`. Nếu mục tiêu là mô phỏng sơ đồ công nghệ, chọn `Blank Process Canvas (v2)`; xem [các loại dashboard và Studio](#6-dashboard-và-studio). **Kết quả:** `Open` hiển thị revision đã xuất bản với KPI và trend; thay đổi draft chưa xuất bản không thay thế revision đó.

## 1. Kiến trúc và Overview

```mermaid
flowchart LR
  OT["Thiết bị và nguồn dữ liệu"] --> A["Acquisition: poll hoặc subscribe"]
  A --> Q["RabbitMQ: chuyển batch"] --> I["Center: ingestion và model engine"]
  I --> T[(TDengine: chuỗi thời gian)]
  I --> P[(PostgreSQL: cấu hình và trạng thái)]
  T --> API["FactoriX API"]
  P --> API --> UI["Web Console"]
```

Khi đã thiết lập role **EDGE**, appliance đọc thiết bị, chuyển các quan sát qua RabbitMQ; ingestion chuẩn hóa, ghi lịch sử và cập nhật trạng thái mới nhất để Console hiển thị. `Connection` mô tả cách tiếp cận nguồn; `Signal` là dữ liệu đã ánh xạ; `Data Model` là cấu trúc trường hoặc giá trị suy ra. Role **CENTER** không thu thập OT cục bộ mà tổng hợp dữ liệu từ các Edge. `FACTORIX_COLLECTOR_MODE` là cờ **legacy, bị bỏ qua**; không còn daemon `factorix_edge`.

Dùng `Overview` để kiểm tra trạng thái Collector, hoạt động thu thập, kết nối và dữ liệu mới nhất. Một Collector chạy mà chưa có kết nối hoặc tín hiệu vẫn có thể không sinh dữ liệu. Đọc cả timestamp và chất lượng thay vì coi mọi số hiển thị đều là số mới. Badge vai trò cho biết node Edge hay Center; badge người dùng cho biết quyền phiên đăng nhập. `Ctrl+K` mở tìm kiếm nhanh để điều hướng.

## 2. Cây tài sản

Cấu trúc ISA-95 minh họa: `Enterprise → Site → Area → Zone → Line → Machine`. Từ trên xuống, các cấp tương ứng doanh nghiệp, cơ sở, khu vực, vùng, dây chuyền và máy. Loại con hợp lệ phụ thuộc cấp cha và template hierarchy; chọn theo vận hành thực tế, không sao chép cấu trúc của ảnh.

1. Vào `Asset Model` → `Asset Hierarchy`, tạo cấp gốc trước nếu chưa có. Dùng màn hình ở ảnh 03 và form ở ảnh 04.
2. Chọn nút cha → `Add resource`; chọn loại con, khai báo tên dễ tìm, mã ổn định, lưu và xác nhận đường dẫn. Lặp lại cho đến Machine. Chọn đúng Site vì kết nối và Add Data lọc theo phạm vi.
3. Chọn tài sản hiện có để xem hoặc sửa thông tin. Khi chuyển cha, chọn đích hợp lệ, kiểm tra lại Site, đường dẫn và binding phụ thuộc. Khi ngừng sử dụng, ưu tiên lifecycle/archive theo quy trình nhà máy thay vì xóa để làm sạch giao diện.
4. Mở `Knowledge Graph` để xem nút và quan hệ đã có, mở rộng lân cận, dùng `Fit` để định vị lại. Graph chưa có liên kết signal/model khi chưa cấu hình chúng; dùng `Asset Hierarchy` để sửa cây.

![Knowledge Graph đã fit cây minh họa](images/05-hierarchy-knowledge-graph.png)

*05 — `Knowledge Graph` sau khi fit đồ thị tài nguyên minh họa.*

## 3. Kết nối và tín hiệu

### Tạo Connection

Vào `Data Collector` → `Connections` → `New connection`. Chọn Site, tên, giao thức và thông tin kết nối phù hợp. Thiết lập xác thực/TLS theo cấu hình nguồn được cấp quyền; lưu và kiểm tra trạng thái hoặc dùng đọc thử trong wizard. Không điền địa chỉ theo ảnh: nguồn phải truy cập được **từ Collector**, không chỉ từ trình duyệt.

| Giao thức trong UI | Chuẩn bị cho Connection | Xác định khi chọn dữ liệu |
|---|---|---|
| `MQTT` | Host/port broker, xác thực/TLS | Topic; đường dẫn trường trong payload nếu là JSON |
| `Modbus TCP` | Host/port thiết bị hoặc gateway | Unit ID, vùng/register, địa chỉ, kiểu giải mã và thứ tự byte/word theo tài liệu thiết bị |
| [OPC UA](opc-ua.md) | Endpoint, chứng thư ứng dụng và chính sách máy chủ | Node ID chính xác, chu kỳ lấy mẫu phù hợp |
| `HTTP / REST` | Base URL, xác thực và chu kỳ đọc | Path nguồn, kiểm tra response và đường dẫn trường |
| `WebSocket` | URL kết nối, xác thực nếu nguồn yêu cầu | Định dạng message, trường nguồn và chu kỳ phát dữ liệu nếu áp dụng |

| `Siemens S7` | Classic S7, host/cổng 102 và rack/slot; với S7-1200/1500 cần PUT/GET được phép và DB không tối ưu | `DB1.DBX10.0`, `DB1.DBW10`; nhập số DB, byte/bit và datatype |
| `Mitsubishi MC / SLMP` | Chọn 3E/4E, Binary/ASCII và TCP/UDP unicast theo GX Works; nhập cổng và route thật của PLC | `D100`, `X1Fh`; chọn device code, radix, số và kiểu |
| `EtherNet/IP (CIP)` | Explicit TCP, thường 44818; chọn Logix hoặc Generic CIP; route nếu cần | `MotorSpeed` cho Logix; `cip:4/100/3` cho Generic CIP, đối chiếu object map của thiết bị |
| `Omron FINS` | FINS/TCP hoặc FINS/UDP unicast, thường cổng 9600; cấu hình node và route theo PLC | `CIO10.02`, `D100`; chọn vùng, số word và bit |
| `Beckhoff ADS / AMS` | TCP 48898, TwinCAT route, cả hai AMS Net ID và ADS runtime port | `GVL.Speed`; symbol hoặc index group/offset |
| `BACnet/IP` | IPv4 unicast UDP, thường 47808; Device Instance và DNET/DADR nếu qua route tĩnh | `analog-value,1,present-value`; chọn object, instance, property |
| `SQL / Database` | PostgreSQL, MySQL/MariaDB hoặc SQL Server; tài khoản chỉ `SELECT`, database và CA tin cậy | Ví dụ `SELECT temperature FROM samples WHERE machine_id = :machine_id`; map cột `temperature` |

Với MQTT lưu mọi sự kiện, nguồn nên gắn định danh riêng cho từng lần đo. Khi dùng [CloudEvents có định danh](../docs/README.md#mqtt-structured-event-receipts), thiết bị có thể phát lại cùng gói sau khi mất xác nhận mà không tạo thêm hàng khi biên nhận còn hiệu lực. Hai lần đo hợp lệ cùng giá trị cần hai mã khác nhau. Với JSON thông thường, cờ DUP không đủ để loại trùng.

Để dùng UDP, chọn đúng `Transport` trong Advanced và cấp riêng `udp://host:port` trong allowlist Collector. Cổng TCP được phép không cấp quyền UDP. Không tự dò frame hay encoding. Mitsubishi hiện dùng định dạng thiết bị tương thích QnA; 1E (A-series), mã thiết bị iQ-R mở rộng và Rockwell PCCC (SLC/PLC-5) chưa hỗ trợ.

Trong bộ chọn Connection (và các bộ lọc nguồn liên quan), **12 giao thức được hiển thị ngang hàng theo thứ tự chữ cái, không chia nhóm hay tab**; tìm kiếm theo tên giao thức, hãng hoặc alias, cũng như mã giao thức đã lưu, giữ nguyên cách hoạt động.

Bảy connector mới chỉ đọc. Quản trị viên cấu hình allowlist cho **host, cổng và TCP/UDP** trước khi kết nối; lưu Connection không tự cấp quyền mạng. SQL mặc định xác thực TLS và hostname: dùng DNS và chuỗi chứng chỉ tin cậy trên Collector. Không tắt TLS để sửa lỗi CA. Phạm vi đã kiểm: 6 giao thức công nghiệp/BMS với simulator, SQL trên container của từng hệ quản trị; chưa chứng nhận trên PLC/BMS thật. Không có CIP implicit I/O, BACnet broadcast/COV hoặc SQL incremental.

![Danh sách Connections](images/06-connections-list.png)

*06 — `Connections`: danh sách và trạng thái của các kết nối mẫu sau khi đã cấu hình.*

![Modal New Connection](images/07-connection-add-modal.png)

*07 — `New Connection`: chọn giao thức và nhập thông tin nguồn, chưa phải bước map tín hiệu.*

### Add Data — năm bước

1. **`Choose target resource`**: chọn tài sản nhận tín hiệu. Kiểm tra đường dẫn và Site trước khi tiếp tục.

   ![Wizard bước chọn tài sản](images/08-add-data-step-1.png)

   *08 — Bước 1: chọn tài sản đích trong cây minh họa.*

2. **`Select data source`**: chọn Connection và chọn một Job có tên hoặc `Create a new Job`. Với Connection vừa tạo, wizard chọn `Default Job`. Kiểm tra mode, chu kỳ, số Field và trạng thái trước khi tiếp tục.

   ![Wizard bước chọn nguồn](images/09-add-data-step-2.png)

   *09 — Bước 2: chọn một Connection của Site đang dùng.*

3. **`Source address`**: đặt tên, chu kỳ (nếu poll) và timeout cho Job; giữ thiết lập topic, Node ID, path theo giao thức. Với SQL, điền query Snapshot, khai báo giá trị đúng kiểu cho từng `:param`, rồi chọn `Run Query Preview`. Kết quả được giới hạn 25 dòng: 0 dòng không phát mẫu, từ 2 dòng trở lên không được bắt đầu thu thập. Chọn cột thời gian nếu cần và dùng `Map preview columns to Fields`. Đọc mẫu trước khi map; nếu lỗi, sửa địa chỉ hoặc Connection thay vì tạo tín hiệu rỗng.

   ![Wizard bước cấu hình địa chỉ nguồn](images/10-add-data-step-3.png)

   *10 — Bước 3: địa chỉ nguồn và kết quả đọc mẫu của kết nối minh họa.*

4. **`Map fields`**: chọn trường trong mẫu, khai báo key, kiểu, đơn vị và các tùy chọn chuyển đổi phù hợp. Ví dụ `$.ambient_temp` chỉ đúng nếu mẫu JSON có `ambient_temp` tại gốc; đổi path theo payload của bạn. Với connector mới, mở `Configure Address`, chọn vùng/kiểu hoặc nhập `Quick-Parse`, kiểm tra địa chỉ dạng chuẩn trước khi lưu. Dùng Browse khi giao thức hỗ trợ (CIP, ADS, BACnet; SQL dùng metadata hoặc cột Preview). Kiểm tra giá trị và kiểu mong đợi.

   ![Wizard bước map trường](images/11-add-data-step-4.png)

   *11 — Bước 4: ánh xạ một trường dữ liệu từ mẫu vào tín hiệu.*

5. **`Review & start`**: đọc lại tài sản, connection, địa chỉ và mapping; kiểm tra tất cả kết quả kiểm tra, sửa mục chưa đạt. Chỉ bấm `Start collecting` khi sẵn sàng ghi cấu hình và nhận dữ liệu.

   ![Wizard bước xem lại và bắt đầu](images/12-add-data-step-5.png)

   *12 — Bước 5: các kiểm tra đã đạt trên ví dụ; ảnh được chụp trước khi bấm `Start collecting`.*

Trong chi tiết Connection, tab `Jobs` cho phép pause/resume từng Job mà không đổi các Job cùng Connection. Chỉ xóa Job khi không còn Field.

Mở `Signals` và tìm tín hiệu mới. Kiểm tra tài sản, key, giá trị mới nhất, timestamp, đơn vị và chất lượng; mở Signal Inspector nếu cần xem thêm. Nếu chỉ có định nghĩa mà không có điểm dữ liệu, kiểm tra Collector, Connection, địa chỉ, mapping và thời gian chờ mẫu tiếp theo.

![Danh sách Signals](images/13-signals-list.png)

*13 — `Signals` với các tín hiệu minh họa đã tồn tại, dùng để đối chiếu giá trị và chất lượng.*

## 4. Data Models và Rules

1. Vào `Data Models`, tạo model. Ở **`Basics`** đặt tên, mô tả và tài nguyên/ngữ cảnh phù hợp. Chọn một máy vừa có Signal để thử nhanh.
2. Ở **`Body`**, xây cấu trúc trường, đặt tên, kiểu và đơn vị. Với một field nhiệt độ, gắn trực tiếp tín hiệu hoặc khai báo rule tính giá trị; giữ đúng kiểu mà widget/recorder cần.
3. Mở **Rule Editor**, gõ `$` để chọn tham chiếu; kiểm tra biểu thức, dữ liệu thiếu và trường hợp chất lượng xấu. Ví dụ model minh họa có thể dùng `$machine[UNIT-17].ambient_temp`; chọn cây và key của bạn thay vì dán tên mẫu.
4. Vào **`Review`**, đối chiếu ngữ cảnh và các field rồi lưu. Mở **`Live body`** để xác nhận field có giá trị, thời gian và chất lượng. Để chuyển kết quả, mở [Integrations](tich-hop-du-lieu.md) và kiểm tra quyền của từng trường đầu ra.
5. Dùng `Duplicate` để tạo bản sao, hoặc `Duplicate to resources…` để tái sử dụng model cho nhiều tài nguyên. Kiểm tra nguồn tham chiếu đã được ánh xạ đúng cho từng tài nguyên; tài nguyên thiếu tín hiệu tương ứng phải được cấu hình trước.

![Danh sách Data Models](images/14-models-list.png)

*14 — Danh sách `Data Models` minh họa sau khi đã có model.*

![Basics của model hiện có](images/15-model-basics-step-1.png)

*15 — Tab `Basics` lúc chỉnh sửa một model hiện có; form tạo mới không điền sẵn các giá trị này.*

![Body và cấu trúc field](images/16-model-body-step-2.png)

*16 — Tab `Body` của model minh họa với cấu trúc trường đã khai báo.*

![Rule Editor](images/17-model-rule-editor.png)

*17 — Rule Editor cho một trường, nơi đặt biểu thức và tham chiếu tín hiệu.*

![Live body của model hiện có](images/18-model-live-view.png)

*18 — `Live body` trên một model minh họa; xem giá trị thực tế sau khi model và nguồn đã hoạt động.*

Rule Engine phân tích AST (cây cú pháp), không chạy Python `eval`. Tham chiếu tín hiệu dùng `$<type>[<name>].<signal>`; có thể đi qua nhiều cấp, ví dụ `$line[L1].machine[M1].status`. Thuộc tính tài sản có dạng `.@name`, `.@code`, `.@type`. Giới hạn biểu thức: 4.000 ký tự (mỗi tham chiếu tính một ký tự), tối đa 2.000 tham chiếu, độ sâu AST 64. Với các hàm có trạng thái, thử trên chuỗi mẫu theo thời gian, không chỉ đọc một giá trị.

#### Bảng tham chiếu đầy đủ 53 hàm tích hợp (5 nhóm)

| Nhóm | Số hàm | Danh sách hàm & Cú pháp | Công dụng |
| :--- | :---: | :--- | :--- |
| **Math** | 24 | `abs(x)`, `floor(x)`, `ceil(x)`, `sqrt(x)`, `exp(x)`, `log(x, base=e)`, `log10(x)`, `log2(x)`, `sin(x)`, `cos(x)`, `tan(x)`, `asin(x)`, `acos(x)`, `atan(x)`, `atan2(y, x)`, `degrees(x)`, `radians(x)`, `sign(x)`, `round(x, digits=0)`, `pow(x, y)`, `hypot(x, y, ...)`, `min(a, b, ...)`, `max(a, b, ...)`, `clamp(x, lo, hi)` | Tính toán đại số, lượng giác, làm tròn, giới hạn biên `[lo, hi]` |
| **Filter (Stateful)** | 9 | `debounce(x, ms)`, `hold(x, ms)`, `avg(x, n)`, `ema(x, alpha)`, `delta(x)`, `rate(x)`, `hysteresis(x, low, high)`, `changed(x)`, `count_changes(x)` | Khử nhiễu, trung bình trượt `n` mẫu, làm mượt EMA, độ biến thiên `delta`/`rate`, đếm số lần đổi trạng thái |
| **String & Cast** | 11 | `str(x)`, `int(x)`, `float(x)`, `bool(x)`, `upper(s)`, `lower(s)`, `concat(a, b, ...)`, `len(s)`, `substr(s, start, length)`, `replace(s, old, new)`, `format(x, digits)` | Ép kiểu, xử lý chuỗi, ghép chuỗi và định dạng số cố định dấu thập phân |
| **Time & Quality** | 6 | `now()`, `ts($ref)`, `latest_ts($ref, ...)`, `age($ref)`, `quality($ref)`, `value_at($ref, time)` | Lấy giờ hệ thống, timestamp nguồn mới nhất (`source_timestamp`), độ trễ `age`, chất lượng `GOOD`/`UNCERTAIN`/`BAD`, truy xuất giá trị quá khứ `value_at` |
| **Logic** | 3 | `if(cond, a, b)`, `coalesce(a, b, ...)`, `isnull(x)` | Rẽ nhánh điều kiện (chỉ tính nhánh được chọn), lấy giá trị khác `null` đầu tiên, kiểm tra `null` |

### Đối chiếu giá trị 0 trong KPI

Mở **Calculation** rồi **Previous calculations** cho trường tính cục bộ dùng `coalesce`. Kiểm tra nhánh đã chọn và tuổi mẫu tại lúc tính. Kết quả 0 có chất lượng tốt vẫn có thể đến từ giá trị dự phòng. Hệ thống kiểm tra tối đa năm biên nhận ngay trước lần hiện tại. Mục thiếu quyền đọc, khác phiên bản hoặc thiếu bằng chứng sẽ không hiện. Không dùng giá trị hiện tại để giải thích một lần tính cũ.

## 5. Storage và Historian

```mermaid
flowchart LR
  D["Ingestion và model engine"] --> TD[(TDengine: raw, recorded, replica)]
  D --> PG[(PostgreSQL: cấu hình, trạng thái và binding)]
  TD --> H["Historian"]
  PG --> E["PostgreSQL Explorer: chỉ đọc"]
```

| Mode trong `Historian` | Khi dùng | Điều kiện để có dữ liệu |
|---|---|---|
| `Raw` (API `operational`) | Kiểm tra tín hiệu vận hành hoặc dữ liệu thu thập gốc | Nguồn hoạt động, chế độ ghi lịch sử vận hành bật và thời điểm còn trong retention |
| `Stored` (API `recorded`) | Theo dõi các field/bản ghi được lưu theo chính sách riêng | Có storage object, binding hợp lệ và recording đã tạo hàng |
| `Reconstructed` (API `reconstructed`) | Dựng dòng thời gian từ các điểm đã ghi. Dùng được cả ở Edge và Center. | Chọn nguồn có lịch sử đã ghi. Với nguồn từ Edge, Center cần quyền và đúng loại lịch sử đã đồng bộ. |

**Đọc đúng khoảng trống.** Đường biểu diễn có thể giữ giá trị giữa hai lần ghi. Các đoạn này không tạo thêm mẫu đo. Kiểm tra thời điểm và chất lượng từng điểm trong `Stored`. Nếu Center chỉ nhận `LATEST`, giá trị hiện tại của nguồn từ xa không thay thế lịch sử.

### Thiết lập bản ghi TDengine

1. Mở `Historian & Storage` → `Storage Management` → `TDengine`. Trong `Objects table`, mở `Database → Supertable → Subtable`. Supertable là schema chung; subtable là bảng cụ thể dùng schema đó. Kiểm tra cột, tags, bindings và trạng thái recording. `Topology` cho thấy cấu trúc; bật `Lineage` để xem nguồn khi có binding.
2. Vào `Create`, tạo database nếu cần riêng retention, rồi tạo supertable nếu chưa có schema phù hợp. Chọn kiểu cột và tag, đặt tên dùng lâu dài. Tạo subtable từ supertable, gán trường đích với signal/model field, chọn trigger `On Change`, `Every Acquisition (Full Stream)`, `On New Event (atomic row per event)` hoặc `Periodic Interval (Resampled)` phù hợp với nguồn, review và xác nhận. Kiểm tra trạng thái ghi và phát sinh mẫu mới đáp ứng trigger. Nguồn có thể là signal/model field local hoặc replica từ Edge đã ghép; binding replica giữ id Center của bản replica và mang origin `REPLICA` (không tạo id local giả). Nếu Edge ngừng chia sẻ hoặc đã archive nguồn đó, bước validate báo `REPLICA_SIGNAL_UNAVAILABLE` thay vì tạo binding hỏng.
3. Với nhiều model dùng cùng cấu trúc, dùng **`Subtables from Data Models`**: **`Supertable`** chọn schema đích → **`Data Models`** chọn các model → **`Fields`** chọn/đối chiếu field, kiểu và mapping → **`Review`** kiểm tra đối tượng dự kiến, xung đột và cấu hình ghi trước khi xác nhận. Quay lại `Objects table` để kiểm tra subtable/binding vừa tạo.

![Objects table](images/19-storage-objects.png)

*19 — `Objects table` ở chế độ TDengine trên hệ đã có các storage object.*

![Topology của TDengine](images/20-storage-topology.png)

*20 — `Topology`: quan hệ giữa các cấp lưu trữ của bộ dữ liệu minh họa.*

![Màn hình mở đầu bulk wizard](images/21-storage-create-wizard.png)

*21 — Màn hình đầu `Supertable` của wizard `Subtables from Data Models`, chưa tạo subtable.*

### PostgreSQL Explorer

Chuyển sang **`PostgreSQL (read-only)`** để tra metadata. `Relationships` xem quan hệ, `Columns & keys` xem cột, khóa và index, `Data preview` xem các hàng được phép. Phiên explorer dùng `SET TRANSACTION READ ONLY` và role `factorix_explorer_ro`; bảng nhạy cảm bị loại khỏi explorer và cột nhạy cảm được che trong preview. Không dùng Explorer để sửa cấu hình hay chạy thao tác quản trị database.

![Relationships của PostgreSQL Explorer](images/22-pg-explorer.png)

*22 — Tab `Relationships` của Explorer; không phải màn hình ghi TDengine hay `Data preview`.*

### Truy vấn, đối chiếu và xuất lịch sử

1. Vào `Historian`, chọn mode và khung giờ có dữ liệu. Dùng `Series Picker` chọn tối đa 8 chuỗi từ Signals, Model fields hoặc Stored theo mode; kiểm tra đơn vị và đúng tài sản/Edge.
2. `Trend` vẽ chuỗi; dùng `Compare` nếu cần khoảng trước đó và `Point Inspector` để kiểm tra điểm cụ thể. Đối chiếu min/max, số hàng và coverage; khoảng rỗng không có nghĩa giá trị bằng 0.
3. `Records` (hoặc `Records (buckets)` khi dữ liệu được downsample) xem hàng hoặc bucket; `Events` xem chuyển chất lượng và gap. `Exports` tạo job CSV/JSON, theo dõi và tải khi xong. Bảo vệ file xuất theo quyền và chính sách lưu giữ của nhà máy.
4. Dùng `Save view…` để lưu lựa chọn chuỗi và thời gian thường dùng, mở lại qua `Views`. View lưu cấu hình truy vấn, không phải bản sao dữ liệu.

Mỗi lượt xuất hỗ trợ tối đa 100.000 mẫu và 32 MiB sau mã hóa. Nếu vượt giới hạn, chia nhỏ khung thời gian hoặc chọn ít nguồn hơn. Giữ nguyên trang đến khi nhận kết quả. Nếu hủy gần lúc hoàn tất, kiểm tra danh sách **Exports** trước khi thử lại.

> **Raw và Stored khác nhau ở nguồn ghi.** `Raw` đọc bảng vận hành của chính signal (mọi mẫu thu thập được). `Stored` chỉ đọc những gì một luật ghi đã lưu cho signal đó. Với signal của Data Model, luật ghi nằm trên **trường của model**, nên dữ liệu được ghi vào bảng riêng của từng máy, ví dụ `condition_aa10_01_ambient_temp`; panel `Stored` nêu rõ tên bảng đang đọc. Vì vậy cùng một khung giờ, `Raw` và `Stored` có thể khác số hàng mà không phải lỗi. Nếu `Stored` trống trong khi `Raw` có dữ liệu, kiểm tra luật ghi của trường model đang bật và đúng máy, không phải chỉ kiểm tra signal.

> **Dữ liệu replica ở Center được gắn nhãn theo loại stream.** Mỗi điểm mang `Replicated live` (stream vận hành) hoặc `Replicated recorded` (stream do Managed Recording tạo), kèm `quality_reason` và cờ `is_null`. Chế độ `operational` chỉ đọc stream live, chế độ `recorded` chỉ đọc stream recorded, nên một bản ghi đã lưu theo chính sách không còn bị hiển thị như quan sát vận hành thô.

> **`Stored` chỉ tải trang mới nhất của khung giờ.** Một lần tải trả tối đa 1.500 hàng đã lưu, lấy từ **cuối** khung giờ về trước, để bảng luôn mở bằng dữ liệu gần hiện tại. Khi chạm mức đó, panel ghi *"Showing the most recent 1,500 stored rows of this window; narrow the range to read older rows."* Muốn xem hàng cũ hơn, thu hẹp khung giờ thay vì cuộn tiếp. `Reconstructed` thì vẫn đọc từ đầu khung giờ vì cần chuỗi step-hold liên tục.

![Historian vẽ Raw](images/23-historian-trend.png)

*23 — Tab `Trend` đang vẽ `Raw`; không minh họa dữ liệu `Stored` hay `Reconstructed`.*

## 6. Dashboard và Studio

| Kiểu | Khi chọn | Bắt đầu |
|---|---|---|
| Grid v1 | KPI, bảng, xu hướng và phân tích nhiều tài sản; cần bố cục đáp ứng kích thước màn hình | `Blank grid dashboard` |
| Process Canvas v2 | Sơ đồ công nghệ, mặt bằng và quan hệ thiết bị; cần vị trí tự do, symbol và connector | `Blank Process Canvas (v2)` |

Vào `Dashboard` → `New dashboard`. Hộp thoại hiện có **hai điểm bắt đầu trống** (`Blank grid dashboard`, `Blank Process Canvas (v2)`) và **template do tenant lưu** từ dashboard có sẵn; không có template built-in trong danh sách này. Tám template built-in dưới đây tồn tại ở backend theo *role* (`GET /api/v1/dashboards/templates` với `include_builtin=true`) và dùng được qua API, nhưng chưa hiển thị trong hộp thoại tạo mới. Template không tạo thiết bị, tín hiệu hoặc dữ liệu lịch sử.

| Template built-in (backend) | Mục đích sử dụng | Chuẩn bị |
|---|---|---|
| `Machine overview` | Tình trạng và chỉ số chính của một máy | Signal trạng thái, tốc độ hoặc field tương đương |
| `Process trends` | Theo dõi nhiều đại lượng theo thời gian | Chuỗi quan sát có lịch sử và đơn vị rõ ràng |
| `Line status board` | Bảng trạng thái dây chuyền hoặc Andon | Mã trạng thái và nhãn cho từng máy |
| `Energy monitoring` | Giá trị điện năng, công suất và so sánh | Signal đo điện; phân biệt công suất tức thời và điện năng tích lũy |
| `Multi-asset comparison` | Đối chiếu cùng chỉ số giữa nhiều máy | Các nguồn đo tương đương và cùng đơn vị |
| `Historical analysis` | Tra cứu số liệu lịch sử theo cửa sổ | Lịch sử đã ghi và khoảng thời gian có dữ liệu |
| `Distribution & ranking` | Phân bố, thứ hạng và tỷ trọng | Chuỗi đủ mẫu hoặc nhiều nguồn dùng chung quy ước |
| `Process mimic canvas` | Sơ đồ quy trình với biểu tượng, luồng và giá trị trực tiếp | Danh sách thiết bị, kết nối vật lý và signal tương ứng |

![Dashboard gallery](images/24-dashboard-gallery.png)

*24 — Danh sách dashboard của hệ minh họa. Hệ trống dùng `New dashboard`, không cần bất kỳ dashboard nào trong ảnh.*

![New dashboard và mẫu](images/25-dashboard-new-modal.png)

*25 — Dialog `New dashboard` để chọn bố cục trống hoặc template đã lưu.*

### Dựng Grid v1

1. Mở Studio. Thêm widget từ Palette, kéo theo lưới 12 cột hoặc đổi kích thước. Bắt đầu với một `Value` và một `Time series` trên cùng tín hiệu để đối chiếu số mới nhất với lịch sử.
2. Chọn widget trong `Inspector`. Tùy loại, cấu hình: `General` tên/mô tả; `Data` nguồn Signal hoặc model field, nhãn, đơn vị và tổng hợp; `Display` định dạng, trục, số thập phân/sparkline; `Thresholds` ngưỡng; `Style` màu và khung; `Dynamic` đổi thuộc tính theo giá trị; `Layout` vị trí, kích thước và breakpoint. Không phải loại nào cũng có mọi tùy chọn.
3. Khi muốn tái sử dụng cho nhiều máy, cấu hình Template Variables (ví dụ `$machine`) và thử lần lượt trên máy có cùng signal key. Đặt time range ban đầu, chế độ `Live` hoặc chu kỳ refresh phù hợp; kiểm tra khi nguồn có gap và khi khung thời gian không có dữ liệu. Đừng đặt ngưỡng vận hành chỉ dựa vào demo.

![Grid Studio và Inspector](images/26-dashboard-grid-editor.png)

*26 — Grid Studio ở chế độ chỉnh sửa, có Palette, lưới và Inspector.*

![Grid v1 trong chế độ xem](images/28-dashboard-grid-example.png)

*28 — Grid v1 đã xuất bản trên dữ liệu minh họa; đây là chế độ xem, không phải Studio.*

### Dựng Process Canvas v2

1. Mở Canvas Studio; dùng `Fit`/zoom, bật grid/snap khi cần. Từ Symbol Palette, thêm symbol, `Label`, `Connector` và `Embed Widget` để nhúng KPI/trend. Kích cỡ `1600×960` trong ảnh là kích cỡ của ví dụ.
2. Chọn đối tượng. Dùng `Label`, `Geometry (px / deg)` và `Style` để đặt tên, tọa độ, kích cỡ, góc xoay và màu; dùng `Layers` để xếp lớp/khóa đối tượng. Vẽ connector theo sơ đồ bạn muốn thể hiện.
3. Trong `Live Bindings`, gắn dữ liệu có thật; dùng `Dynamic properties` để biểu diễn trạng thái, mức đầy hoặc thay đổi màu theo ngưỡng. `Click Action (View Mode)` cấu hình mở trend hoặc điều hướng khi xem nếu phù hợp. Đây là giám sát, không phải lệnh điều khiển thiết bị.
4. `Fit` và xem Preview để kiểm tra cả phần dưới sơ đồ, biểu tượng, connector và widget; thử click action với quyền người xem.

### Nối thiết bị, symbol tự nhập và dữ liệu trên sơ đồ

Dùng đường nối giữa hai cổng hoặc điểm neo để liên kết đối tượng. Đường mới có tên mặc định `Connection`. Trong `Shapes`, `Annotation line` và `Annotation arrow` chỉ dùng để chú thích. Vẽ chúng giữa hai thiết bị không tạo liên kết. Trong Inspector, `Stroke color (#RRGGBB)` đổi màu nét. Studio chưa có bộ chọn độ dày nét.

Khi tạo ba sơ đồ mẫu, Studio dùng nét liền cho cả 10 đường nối. Hai nhánh lấy áp cao và thấp từ tấm lỗ đến `PDT-101` trong `Differential pressure` có độ dày 1. Tám đường công nghệ còn lại có độ dày 4. Đây là đơn vị trên canvas, không phải mm. Bản vẽ giữ nguyên nhãn đã nhập, độ dày và kiểu nét đã lưu. Khi cả tiêu đề động và nhãn đều trống, ký hiệu hiển thị tên trong thư viện hiện tại. [Xem cách đọc chuyển động của đường nối](thao-tac-web-console.md#tìm-và-dùng-ký-hiệu-trong-studio).

- **16 điểm nối trên hộp bao:** khi chọn hoặc rê chuột một symbol, shape, label hay ảnh trong Studio, hộp bao hiện 16 điểm neo `bbox_00`–`bbox_15` — 4 góc và 3 điểm chia đều (1/4, 1/2, 3/4) trên mỗi cạnh, đánh số theo chiều kim đồng hồ từ góc trên trái. Kéo từ một điểm sang điểm của đối tượng khác để tạo connector trong **một** bước Undo; thả vào khoảng trống, bấm `Esc` hoặc mất pointer capture sẽ hủy và không đổi document. Điểm neo xoay cùng đối tượng; connector bám theo khi di chuyển, đổi kích thước hoặc xoay, và chọn `Straight` hoặc `Orthogonal` trong `Routing` ở Inspector. Điểm neo chỉ có ở chế độ chỉnh sửa (không hiện ở Preview/View); bật `Symbol ports` để hiện thêm các cổng của ký hiệu. Đối tượng ẩn không nhận nối; đối tượng khóa vẫn nhận nối nhưng không di chuyển/resize.
- **Symbol tự nhập:** `Symbols` → `Custom` → `Import symbol` nhận PNG (khuyến nghị nền trong suốt) hoặc SVG tĩnh. SVG được kiểm tra theo allowlist và chuyển thành PNG ngay trên trình duyệt — backend chỉ nhận data URL PNG. Định nghĩa thuộc riêng dashboard đang mở và dùng lại được nhiều lần; tối đa 24 định nghĩa, cạnh dài ≤512 px, ảnh ≤400.000 ký tự, cả document v2 ≤2 MB. Đợt này không có thư viện dùng chung giữa dashboard hay tenant.
- **Dữ liệu trên symbol:** mỗi symbol native hoặc symbol tự nhập nhận tối đa 20 nguồn; tick tối đa 3 nguồn để hiện readout cạnh hình (giá trị mới nhất, đơn vị và chất lượng). Không tick nguồn nào (`[]`) nghĩa là không có readout; symbol cũ chưa cấu hình vẫn giữ badge mặc định như trước. Đặt `Click Action` = `Show live data` để bấm vào symbol ở chế độ View mở bảng tất cả nguồn của object đó; bảng và readout hiển thị giá trị mới nhất đang subscribe, không phát lại lịch sử.

![Canvas Studio](images/27-dashboard-canvas-editor.png)

*27 — Canvas Studio với Symbol Palette, các lớp và Inspector của đối tượng.*

![Canvas v2 với trend và KPI đã tải](images/29-dashboard-canvas-example.png)

*29 — Canvas v2 minh họa ở chế độ xem: sơ đồ đầy đủ tại zoom 49%, trend hai trục và KPI `Supply Pressure` đã hiển thị.*

### Lưu, xuất bản và vận hành

Trong **Validate**, chọn một cảnh báo để mở đúng nguồn của biểu đồ. Đọc thứ tự nguồn, nhãn, tên model và đường dẫn trường. Tên thiết bị nhóm các nguồn trong danh mục chưa đủ để xác định nơi phát của một trường tổng hợp.

- **`Preview`** để thử dữ liệu, time range và bố cục; **`Validate`** để sửa lỗi cấu hình; **`Save`** để lưu draft; **`Publish`** để tạo revision cho người xem. Mở lại qua `Open` để kiểm tra đúng revision và quyền.
- Trong catalog, `Duplicate` để làm biến thể; `Import JSON`/`Export JSON` để chuyển cấu hình. Sau khi import, xem lại các tham chiếu dữ liệu vì ID tại môi trường khác có thể không tồn tại. `Archive` để đưa khỏi danh sách active; xem mục `Archived` để khôi phục khi cần.
- Schema v2 là strict: runtime cũ hơn có thể từ chối khi ghi/validate document đã dùng `custom_symbols`, `custom_symbol_id`, `display_binding_ids` hay `anchor_geometry`. Vì vậy không rollback riêng backend hoặc frontend sau khi đã có document dùng trường mới; cần giữ runtime hiểu schema mới, hoặc khôi phục revision trước tính năng qua quy trình được hỗ trợ.
- Ở chế độ xem, chọn biến dashboard, khoảng thời gian và tốc độ làm mới; `Kiosk` dành cho màn hình giám sát. Chọn `Ad Hoc Trend`, `View data` hoặc toàn màn hình widget khi menu loại widget đó có hỗ trợ.

<a id="từ-điển-đầy-đủ-49-loại-widget-8-nhóm"></a>

### Từ điển đầy đủ 50 loại widget (8 nhóm)

| Nhóm | Mã `type` | Tên hiển thị | Mô tả chức năng chính |
| :--- | :--- | :--- | :--- |
| **Value (6)** | `kpi` | Value | Hiển thị 1 giá trị nổi bật kèm sparkline, so sánh và ngưỡng màu |
| | `gauge` | Gauge | Đồng hồ đo dạng tròn, bán nguyệt hoặc thanh ngang |
| | `progress` | Progress | Thanh tiến độ giá trị thực tế so với mục tiêu cố định hoặc tín hiệu |
| | `bullet` | Bullet indicator | Thước Bullet hiển thị giá trị thực, vạch mục tiêu và dải định tính |
| | `range_indicator` | Range & deviation | Giá trị hiện tại đặt trong dải vận hành cho phép và điểm mục tiêu |
| | `value_grid` | Value grid | Lưới thẻ số liệu gọn nhẹ cho nhiều nguồn không đồng nhất |
| **Status (2)** | `status` | Status | Đèn/nhãn trạng thái ánh xạ giá trị sang nhãn chữ và màu sắc |
| | `alarm_summary` | Alarm summary | Đếm sự cố đang hoạt động và cần xử lý trong phạm vi được xem. Không cần gán tín hiệu. |
| **Trend (6)** | `timeseries` | Time series | Đồ thị đường/vùng/bậc/cột tối đa 20 chuỗi từ Historian |
| | `state_timeline` | State timeline | Dải màu trạng thái theo thời gian, mỗi chuỗi 1 hàng |
| | `sparkline_matrix` | Sparkline matrix | Bảng gọn có đồ thị sparkline nội tuyến và giá trị mới nhất |
| | `status_history` | Status history | Ma trận trạng thái rời rạc theo bucket thời gian cố định |
| | `gantt` | Interval Gantt | Biểu đồ Gantt khoảng thời gian hoạt động kèm độ phủ dữ liệu |
| | `deviation_chart` | Deviation chart | Độ lệch dấu, phần trăm hoặc tỷ số so với giá trị tham chiếu |
| **Compare (9)** | `bar` | Bar chart | Biểu đồ cột so sánh tối đa 20 giá trị |
| | `pie` | Pie chart | Biểu đồ tròn/Donut thể hiện tỷ trọng tối đa 12 giá trị |
| | `heatmap_matrix` | Matrix heatmap | Bản đồ nhiệt 2D giữa tài sản/nguồn và thời gian hoặc hạng mục |
| | `pareto` | Pareto chart | Cột xếp hạng giảm dần kèm đường % tích lũy |
| | `waterfall` | Waterfall bridge | Biểu đồ thác nước cộng dồn đóng góp âm/dương |
| | `radar` | Radar profile | Đồ thị mạng nhện so sánh 3–20 chỉ số |
| | `parallel` | Parallel coordinates | Đồ thị đa trục song song đồng bộ dấu thời gian (3–12 trục) |
| | `treemap` | Treemap hierarchy | Bản đồ ô phân cấp diện tích theo trọng số không âm |
| | `sankey` | Sankey flow | Biểu đồ luồng hướng dòng chảy năng lượng/vật tư |
| **Distribution (11)** | `histogram` | Histogram | Phân bố tần suất của 1 chuỗi trong cửa sổ thời gian |
| | `scatter` | XY scatter | Tương quan 2 chuỗi theo cặp dấu thời gian hoặc quỹ đạo |
| | `heatmap_distribution` | Time distribution | Histogram 2D theo thời gian |
| | `calendar_heatmap` | Calendar heatmap | Lịch nhiệt theo ngày hoặc giờ |
| | `boxplot` | Box plot | Trung vị, tứ phân vị, râu và ngoại lai giữa các nhóm |
| | `ohlc` | OHLC range | Nến Mở/Cao/Thấp/Đóng theo từng bucket thời gian |
| | `wind_rose` | Polar distribution | Phân bố cực theo góc hướng và độ lớn |
| | `operating_envelope` | Operating envelope | Điểm XY trong vùng đa giác/chữ nhật vận hành an toàn |
| | `spc` | SPC control chart | Biểu đồ kiểm soát Shewhart kèm giới hạn kiểm soát |
| | `frequency_spectrum` | Frequency spectrum | Phổ tần số từ bin có sẵn hoặc tính FFT |
| | `capability_distribution` | Capability distribution | Histogram năng lực quy trình kèm chỉ số `Cp` / `Cpk` |
| **Table (6)** | `latest_table` | Latest values | Bảng giá trị mới nhất, chất lượng và độ tươi tối đa 50 nguồn |
| | `history_table` | History table | Bảng bản ghi Historian tối đa 10 chuỗi |
| | `asset_comparison` | Asset comparison | Ma trận so sánh nhiều tài sản theo các cột tùy chọn |
| | `summary_table` | Summary statistics | Bảng thống kê min, max, avg, stddev, count, delta |
| | `pivot_table` | Pivot table | Bảng tổng hợp chéo theo bucket thời gian và nguồn |
| | `event_log` | Event & quality log | Dòng nhật ký sự kiện, chuyển trạng thái chất lượng và gap |
| **Industrial (5)** | `equipment` | Equipment | Thẻ thiết bị tổng hợp trạng thái và tối đa 6 giá trị |
| | `collection` | Dynamic collection | Lặp lại mẫu bố cục widget cho tập hợp tài sản được chọn |
| | `node_graph` | Node topology | Đồ thị nút-cạnh có hướng |
| | `spatial_heatmap` | Spatial overlay | Điểm đánh dấu và bản đồ nhiệt trên tọa độ mặt bằng |
| | `geomap` | Offline geomap | Bản đồ tọa độ nội bộ chạy hoàn toàn offline |
| **Content (5)** | `text` | Text | Văn bản Markdown (tiêu đề, đậm, nghiêng, danh sách, code, link) |
| | `image` | Image | Ảnh nhúng cục bộ (`PNG`, `JPEG`, `WebP`, `GIF`) |
| | `divider` | Divider | Đường phân cách ngang/dọc có nhãn tùy chọn |
| | `link` | Link | Nút/thẻ liên kết sang dashboard hoặc trang FactoriX khác |
| | `dashboard_list` | Dashboard list | Danh sách dashboard có tìm kiếm để điều hướng nhanh |

### Thư viện 96 ký hiệu SVG công nghiệp (11 nhóm)

| Nhóm (11) | Số lượng | Danh sách Symbol ID |
| :--- | :---: | :--- |
| **Vessels & Storage** | 9 | `vessel_vertical`, `vessel_horizontal`, `tank_rectangular`, `silo`, `hopper`, `reactor`, `mixing_tank`, `boiler`, `stockpile_covered` |
| **Rotating Equipment** | 11 | `motor`, `pump_centrifugal`, `pump_pd`, `compressor`, `fan`, `blower`, `turbine`, `agitator`, `crusher_rotor`, `mill_grinding`, `dynamic_classifier` |
| **Valves & Actuators** | 12 | `valve_globe`, `valve_motorized`, `valve_three_way`, `valve_reducing`, `valve_safety_relief`, `valve_gate`, `valve_ball`, `valve_butterfly`, `valve_control`, `valve_check`, `valve_solenoid`, `rotary_airlock` |
| **Piping & Flow** | 10 | `strainer_y`, `steam_trap`, `orifice_plate`, `sight_glass`, `sample_point`, `pipe_straight`, `pipe_elbow`, `pipe_tee`, `pipe_reducer`, `flow_arrow` |
| **Instruments & Sensors** | 10 | `transmitter_dp`, `level_switch`, `loop_controller`, `sensor_generic`, `transmitter`, `meter_pressure`, `meter_temperature`, `meter_flow`, `meter_level`, `truck_scale` |
| **Electrical & Power** | 7 | `transformer`, `circuit_breaker`, `switch_disconnector`, `generator`, `busbar`, `vfd_inverter`, `battery_bank` |
| **Material Handling** | 12 | `conveyor_belt`, `roller_conveyor`, `elevator_hoist`, `agv_unit`, `reclaimer_bridge`, `belt_weigh_feeder`, `bag_loader_station`, `bulk_loading_spout`, `screw_conveyor`, `bucket_elevator`, `boom_stacker`, `vibrating_screen` |
| **Discrete Equipment** | 5 | `machine_enclosure`, `robot_arm`, `press_unit`, `workstation`, `bag_packer_rotary` |
| **Thermal & Process** | 11 | `heat_exchanger`, `furnace_oven`, `cooling_tower`, `filter_unit`, `separator_unit`, `cyclone_preheater`, `precalciner`, `kiln_rotary`, `cooler_grate`, `baghouse`, `electrostatic_precipitator` |
| **Safety & Utility** | 5 | `rupture_disc`, `status_lamp`, `warning_marker`, `ventilation_unit`, `utility_door` |
| **Shapes & Annotation** | 4 | `shape_rect`, `shape_ellipse`, `shape_diamond`, `shape_label_box` |

## 7. Edge và Center

Xem [vận hành nhiều Edge trên một Center](van-hanh-edge-center.md) để đối chiếu quyền từng thao tác, gỡ và khôi phục tài sản, kiểm tra phạm vi chia sẻ và đọc Dashboard khi gián đoạn.

Xem [cách kiểm tra liên kết Edge và Center](kiem-tra-lien-ket-edge-center.md) để phân biệt trạng thái kết nối, độ mới của dữ liệu và tiến độ bù lịch sử.

**Edge** thu thập tại cơ sở và vận hành ngay cả khi chưa ghép. **Center** quản lý Fleet và nhận dữ liệu được cho phép từ một hoặc nhiều Edge. Quickstart nội bộ không yêu cầu ghép nối. Ảnh 30–33 là **một Edge chưa ghép**; không minh họa Fleet trên Center hoặc chứng minh luồng hai node.

```mermaid
sequenceDiagram
  participant E as Edge tại cơ sở
  participant C as Center Fleet
  participant T as TDengine tại Center
  C->>E: Probe và khám phá endpoint TLS
  Note over E,C: Quản trị viên xác minh danh tính và hoàn thành pairing
  E->>C: Heartbeat, catalog và dữ liệu được phép
  C-->>E: RECEIVED khi đã tiếp nhận bền vững
  C->>T: Materialize lịch sử replica
  T-->>C: Ghi thành công
  C-->>E: APPLIED sau khi đã áp dụng
```

### Ghép nối và chọn phạm vi

1. Đăng nhập đúng vai trò trên từng máy. Tại Edge, kiểm tra **Signals** có giá trị mới và chất lượng tốt. Mở **Center Connection → Allow pairing**, chọn các tài sản hoặc tín hiệu cần loại khỏi phạm vi chia sẻ rồi bấm **Generate pairing code**. Mã dùng một lần, có hiệu lực 10 phút. Chỉ chuyển mã qua kênh quản trị tin cậy. Không ghi mã vào ảnh hoặc biên bản.
2. Tại Center, mở **Edge Instances → Add Edge**. Nhập địa chỉ Edge mà Center truy cập được. Mở **Advanced Settings (TLS Port & Center URL)** để kiểm tra cổng và URL HTTPS mà Edge có thể dùng để gọi về Center. Không dùng địa chỉ loopback của máy quản trị để ghép hai máy ở xa nhau.
3. Bấm **Test Connection**. Với cổng mặc định trên giao diện là 8080, Center khám phá địa chỉ được Edge công bố qua HTTP, sau đó kiểm tra danh tính qua HTTPS, thường ở cổng 8443. Với cổng TLS tùy chỉnh, dùng cổng thực tế được công bố. Chọn **Continue to Trust Verification**, đối chiếu dấu vân tay SHA-256 với Edge qua kênh tin cậy. Dừng lại nếu có sai khác.
4. Xác nhận dấu vân tay, nhập mã ghép rồi chọn **Connect Edge**. Xem trước vị trí gắn nhánh và dùng **Attach & Finish**. Nếu bước gắn chưa hoàn tất, kiểm tra liên kết đã tạo trong **Edge Instances** trước khi thử lại. Lặp riêng cho từng Edge với mã của chính máy đó.
5. Mở **Signals** tại Center. Chọn đúng Edge, so tên tài sản, thời điểm thu, chất lượng và giá trị với nguồn. Dùng **View in graph** để kiểm tra nhánh khi hai máy có tên điểm giống nhau. Kiểm tra quyền chia sẻ và chính sách lưu trước khi đối chiếu lịch sử. Xem [cách gắn hai nhà máy vào cùng một khu vực](van-hanh-edge-center.md) và [phân biệt heartbeat, Live và History](kiem-tra-lien-ket-edge-center.md).

![Center Connection trên Edge chưa ghép](images/30-edge-center-connection.png)

*30 — `Center Connection` tại Edge chưa ghép, không phải dialog `Add Edge` trên Center.*

### Chính sách và tạm dừng

- Chọn đúng phạm vi tài sản và stream trước khi đồng bộ. Quy tắc kế thừa theo cây cha; `LOCAL_ONLY` chặn gửi dữ liệu thuộc phạm vi áp dụng. Loại trừ field áp dụng cả bên trong model body lồng nhau; chính sách được kiểm lại trước khi gửi hàng đã xếp trong outbox. Thay đổi policy không tự xóa bản đã áp dụng ở Center.
- Trong **Synchronization**, phân biệt **Local Paused**, **Center Paused** và **Security Suspended**. Nút **Pause** hoặc **Resume** ở Edge chỉ thay đổi tạm dừng cục bộ; gỡ một nguyên nhân không khôi phục truyền nếu nguyên nhân khác vẫn còn. Heartbeat không tự xóa tạm dừng cục bộ.
- Mở một Edge trong `Edge Instances` → tab `Overview` của **Edge Detail** hiển thị **7-Axis Fleet & Sync Health** để phân biệt trạng thái kết nối, runtime, kết nối OT, lưu trữ, đồng bộ, metadata và độ mới dữ liệu. Trạng thái TDengine dựa trên phép thử kết nối từ Edge; nó không chứng minh rằng một bản ghi cụ thể đã được ghi thành công. Dấu `—` nghĩa là chưa có thông tin.

![Policies tại Edge Not Paired](images/31-edge-sync-policies.png)

*31 — `Policies` trong trạng thái `Edge Not Paired`; ảnh không hiển thị một chính sách đã áp dụng.*

### Đồng bộ trực tiếp, lịch sử và backfill

Trên **Edge Instances**, xem **Last history write** để biết lần gần nhất Center xác nhận ghi lịch sử cho từng Edge. Nếu chưa có bằng chứng sau nâng cấp hoặc mất quyền xem, mốc này có thể để trống. Một lô bù dữ liệu cũ vẫn làm thay đổi mốc ghi. Xem tuổi mẫu và kết nối riêng.

Trong **Progress**, số việc đang chờ được cập nhật riêng. Khi mở tổng các bản ghi còn giữ, hãy so thời điểm của hai lần đo. Các yêu cầu trong năm giây có thể dùng chung kết quả. Với **Historian**, nếu thiếu biên nhận khớp trường, bản ghi đó được bỏ khỏi kết quả. Nếu không xác minh được độ phủ hoặc vượt 5.000 hàng cần đối chiếu, chọn khoảng hẹp hơn. Trạng thái UNKNOWN chưa đủ để kết luận mất dữ liệu.

- `latest_signal`/`latest_model` có thể gộp về giá trị mới nhất trên từng nguồn; khi hai sự kiện trùng epoch và timestamp, thứ tự đầy đủ `(epoch, timestamp, sequence)` quyết định giá trị mới nhất, nên event có sequence lớn hơn vẫn thắng. Không dùng lane latest để suy ra số bản ghi lịch sử. Catalog truyền metadata theo chunk và delta, bao gồm storage inventory/binding; mọi thay đổi metadata (resource, signal — kể cả bulk, connection, Data Model, dashboard đã xuất bản) đều ghi một delta trong cùng giao dịch nghiệp vụ, nên thay đổi không bị mất khi Edge offline. Revision catalog cấp tuần tự theo tenant bằng một counter có khóa; sender chỉ gửi dải revision **liên tục** và chỉ tiến `last_pushed_catalog_rev` sau khi gửi thành công, nên một lỗ hổng revision sẽ giữ các delta phía sau lại thay vì bỏ qua. Dữ liệu cần metadata tương ứng trước khi materialize. Mỗi chunk snapshot có tối đa 250 mục theo mặc định và payload JSON chuẩn hóa không vượt 512 KiB (không tính phần bao ngoài). Nếu riêng một mục không vừa, Edge báo `CATALOG_ITEM_TOO_LARGE` và không gửi snapshot; kiểm tra các mục metadata hoặc dashboard có cấu hình quá lớn trước khi thử lại.
- Center kiểm tra phiên bản envelope và `canonical_hash`. `RECEIVED` xác nhận tiếp nhận, **không** xác nhận truy vấn Historian được. Bản ghi lịch sử chỉ `APPLIED` sau khi ghi TDengine thành công; các STables `rep_*` phân kiểu và dùng `(ts, event_key)` để không gộp nhầm hai sự kiện cùng timestamp. Checkpoint theo dải liên tiếp không che lỗ hổng giữa các dải.
- Edge đã ghép cặp ghi metadata và outbox trong cùng giao dịch PostgreSQL sau khi xác nhận các lần ghi TDengine. Nếu không thể ghi outbox, kiểm tra `CAPTURE_FAILED` theo nguồn, kiểu dữ liệu và epoch; khi hết hạn mức, kiểm tra `SYNC_CAPACITY_EXCEEDED`. Việc Edge vẫn thu dữ liệu không có nghĩa Center đã nhận. Bản ghi capture bền vững ghi nhật ký trước khi worker ghi lịch sử vào TDengine. Khi worker không còn giữ khóa, Edge có thể đối chiếu nhật ký với TDengine mà không chờ RabbitMQ phát lại; chỉ bản ghi lịch sử xác nhận được mới vào outbox, không tự tạo `latest_signal`. `CAPTURE_RECONCILE_NOT_FOUND` nghĩa là không tìm thấy hàng; `CAPTURE_RECONCILE_UNVERIFIABLE` nghĩa là không đủ bằng chứng để xác nhận. Đây là cảnh báo về khoảng trống cần kiểm tra, không phải bằng chứng mất dữ liệu. Đã kiểm thử với PostgreSQL, TDengine và RabbitMQ thật: sau khi mô phỏng lỗi commit và khởi động lại worker đến khi RabbitMQ hết lượt phát lại, Edge phục hồi được bản ghi lịch sử. Kiểm thử với PostgreSQL, TDengine và RabbitMQ thật cũng xác nhận: khi worker thoát đột ngột (`os._exit(137)`) sau khi ghi TDengine nhưng trước khi commit PostgreSQL, cơ chế đối chiếu nhật ký khôi phục đúng bản ghi lịch sử mà không tạo `latest_signal`. Kết quả này không thay thế nghiệm thu trên hai nút Edge–Center đã ghép cặp. Kiểm tra DLQ và dùng **Preview** trước khi backfill từ dữ liệu còn lưu tại Edge.
- Materializer chọn công bằng theo Edge; `WAITING_METADATA` có backoff để đợi catalog thay vì retry liên tục.
- Sau khi phục hồi Center từ backup, Edge đối chiếu checkpoint phía Center với các dải ACK đã lưu theo epoch. Với epoch hiện hành, Edge có thể xếp lại các bản ghi còn giữ và kiểm tra policy hiện tại trước khi gửi. `CENTER_BACKUP_REGRESSION` báo phần lịch sử đã được ACK mà Edge không còn giữ, kể cả khi cả dải đã bị dọn. Nếu dữ liệu thuộc epoch sau reset đã bị dọn trước khi nâng lên migration `0022`, Edge không thể suy ra ACK theo epoch cho phần đã dọn. Đối chiếu Historian và dùng **Preview** trước khi backfill dữ liệu còn giữ. Các kiểm thử này mô phỏng checkpoint lùi; chưa nghiệm thu phục hồi từ backup trên cặp đã triển khai.
- Trong **Synchronization → Backfill**, chọn **Origin Edge** (trên Center), **History Representation** và **Source scope**. Chọn **All sources** hoặc chọn nguồn cụ thể: tài sản/tín hiệu cho lịch sử tín hiệu, Data Model cho snapshot, hoặc đường dẫn field của model cho lịch sử đã ghi. Tài sản chỉ bao gồm tín hiệu gắn trực tiếp. Field hiển thị trong catalog chưa chắc có binding ghi lịch sử.
- Bấm **Preview** cho khoảng `[from, to)`. Với bộ lọc nguồn, dải đã replicate dựa trên bản ghi được xác nhận trong đúng phạm vi; `—` nghĩa là chưa đủ bằng chứng, không phải số 0. Hai đầu mút không đảm bảo mọi mẫu giữa chúng đều có. Trước khi gửi job có bộ lọc, nâng cấp Edge nguồn lên phiên bản hỗ trợ bộ lọc; hoàn tất hoặc hủy các job lịch sử đã ghi đang chạy trước khi nâng cấp.
- Chỉ tạo job khi đúng nguồn, policy và cửa sổ. Theo dõi Progress; job được đọc từng trang theo cursor. Khi đọc storage lỗi, job giữ `RUNNING`, cursor và bộ đếm không tiến ở trang lỗi, không enqueue trang dở; xem thông báo và chờ retry sau khi storage phục hồi. Khi xong, đối chiếu đúng khoảng/chuỗi trong Historian ở Center, nhất là đoạn báo `PARTIAL` hoặc `UNAVAILABLE`. Dữ liệu đã hết retention ở Edge không thể được khôi phục bằng backfill từ Edge đó. Nếu cần lấy lịch sử của 30 ngày trước, hãy kiểm tra thời điểm sớm nhất còn lưu trong **Preview** thay vì chỉ dựa vào số ngày retention đã cấu hình.
- Backfill lịch sử đã ghi giữ nguyên ngữ nghĩa gốc: `event_key` lưu trong bảng vật lý, `data_epoch`, quality/`quality_reason`, `is_null` và source/publish timestamp. Cursor là composite `(timestamp, event_key)`, nên nhiều bản ghi cùng timestamp không bị bỏ sót hay gộp làm một. Không bản ghi NULL nào bị lọc và không bản ghi `BAD` nào bị đổi thành `GOOD` khi replay.

![Backfill Coverage Preview](images/32-edge-backfill-preview.png)

*32 — Ảnh từ phiên bản trước khi bổ sung **Source scope**. Preview trả về cửa sổ còn giữ trên Edge chưa ghép; chưa có dải replicate hay số thiếu xác định và không có job được chạy.*

![Sync Health trên Edge chưa ghép](images/33-edge-sync-health.png)

*33 — `Sync Health` tại Edge chưa ghép; không phải trạng thái của một Fleet đang đồng bộ.*

### Model tập trung, luân chuyển thông tin xác thực và reset

- Enterprise Data Model tại Center có thể tham chiếu tài sản/tín hiệu replica đã có trong catalog. Kiểm thử riêng ngữ cảnh nhiều Edge, chất lượng và dữ liệu thiếu. Central Managed Recording nhận fresh live events đủ điều kiện; replay/backfill không tạo sự kiện recording `ON_CHANGE` mới chỉ vì dữ liệu vừa đến.
- Luân chuyển thông tin xác thực qua quy trình Fleet: `PENDING_DELIVERY → DELIVERED → CONFIRMED`. Chỉ coi hoàn tất khi có xác nhận thông tin mới, nhất là khi Edge offline trong lúc yêu cầu. Không chép bí mật vào log hoặc issue.
- Reset telemetry ảnh hưởng dữ liệu và epoch: sao lưu và xác nhận phạm vi trước khi thao tác. `replication_epoch_transitions` lưu chuyển epoch để gửi lại khi có mạng; epoch cũ bị chặn, không dùng reset như một cách sửa coverage. Sau reset đối chiếu epoch và luồng dữ liệu mới ở hai đầu.

## 8. Vận hành và xử lý sự cố

- Sao lưu và khôi phục đồng bộ **chưa hoàn tất nghiệm thu**: công cụ bảo mật hiện có định dạng archive mã hóa AES-256-GCM v2, maintenance barrier/fencing và restore PostgreSQL cùng spool/cấu hình đã thử trên PostgreSQL 17 cô lập. Adapter TDengine/RabbitMQ đầy đủ, backlog/outbox liên tục, khôi phục đồng bộ cả ba dịch vụ và tích hợp lifecycle vẫn đang mở; không coi kịch bản RabbitMQ đơn lẻ là phục hồi toàn bộ. Một drill cô lập tùy chọn trên TDengine 3.4.3.9 đã lấy dump `taosdump` thật của một DB tổng hợp, ghi thành archive mã hóa partial qua CLI, trích xuất đúng byte đã xác minh rồi khôi phục chỉ từ cây đã trích xuất sang container đích trắng riêng; 5 bản ghi có NULL, timestamp ms, tag, 2 bảng con và schema khớp, nguồn không đổi, sai khóa/mật khẩu bị từ chối và staging đích ghi được nên không báo checkpoint bị tắt. Đây vẫn là bằng chứng thành phần một DB, chưa phải phục hồi engine đồng bộ/đầy đủ, chưa thử ngắt giữa chừng hoặc tiếp tục từ checkpoint; công cụ chỉ tách staging owner-private kiểu drill và chưa thay thế adapter/khôi phục đầy đủ. Phía Acquisition publisher có sửa đơn vị offline: nếu lệnh flush bị hủy khi đang ghi spool SQLite, lệnh ghi được hoàn tất trước; lỗi hoặc spool đầy trả lại đúng lô cũ vào RAM theo thứ tự thay vì làm mất, còn ghi thành công không bị nhân đôi. `drain_and_close` báo `AcquisitionDrainIncomplete` kèm số bản ghi chỉ còn trong RAM/in-flight nếu không ghi bền được; đây chưa phải participant dừng ghi/ACK/fencing, chưa có receipt liên tiến trình hay bằng chứng container dừng sạch bằng Docker/tini. Entrypoint đã được sửa và kiểm bằng process fixture cô lập để truyền lỗi con, dọn HTTP/HTTPS/watcher và worker khi dừng; vẫn chưa chứng minh watcher restart/timeout, hard kill hay fence ghi, và lỗi SQLite không được coi là an toàn để chốt backup. Ở phía ingestion, consumer bỏ qua handler và trả outcome riêng `REQUEUE_ON_STOP` (nack requeue trực tiếp, không ACK/reject hay tăng DLQ kể cả chạm delivery limit) nếu worker đã bắt đầu dừng; decode kiểm lại trạng thái dừng trước decode/quarantine và trong khóa pending trước khi thêm envelope. Đây là guard đơn tiến trình/đơn vị offline, chưa chứng minh chính sách requeue của broker, trạng thái ready/unacked/DLQ, fence ghi PG/TD hay tiến trình container đã dừng sạch. Drill RabbitMQ thật tùy chọn trên mạng nội bộ riêng đã kiểm chứng consumer dừng: một message đã vào handler ACK, delivery thứ hai chờ semaphore được `REQUEUE_ON_STOP` nack requeue, client verify độc lập đọc đúng message thứ hai có redelivered=true và body/id khớp, retry/DLQ bằng 0, sau ACK hàng đợi trống và cleanup còn 0 tài nguyên thử; baseline thiếu guard bị fail. Đây chỉ là fixture broker/consumer cô lập, chưa chứng minh Docker/tini, ghi PG/TDengine, HA policy hay phục hồi lạnh. Các script legacy gồm dump PostgreSQL/TDengine, `spool.sqlite` nhất quán giao dịch, TLS identity và manifest SHA-256; không bật lại thu thập trước khi kiểm fingerprint TLS/backlog. Không dùng `down -v` cho môi trường có dữ liệu cần giữ. Ở profile managed, ứng dụng khởi động verify-only; chỉ một migration job giới hạn được DDL bằng quyền migrator, khác với đường legacy/embedded có thể chạy `alembic upgrade head`. Kiểm tra log migration và một Alembic head sau nâng cấp theo phạm vi được duyệt.
- Web Console mặc định ở `:8080`; listener HTTPS peer (thường `:8443`) không chạy background worker. Tiến trình đủ điều kiện giữ PostgreSQL advisory lock `74200901` để chỉ một leader chạy công việc nền. Sau restart kiểm tra readiness và việc tiếp tục xử lý, không suy ra có hai leader chỉ vì có hai cổng.
- Không commit `.env`, thư mục `/tls/`, khóa riêng, token bootstrap/peer hoặc log chứa thông tin xác thực. Giới hạn truy cập theo phân vùng mạng, dùng TLS cho peer, kiểm tra fingerprint và bảo vệ dữ liệu export.

| Hiện tượng | Kiểm tra trước | Kết quả mong đợi |
|---|---|---|
| Collector offline hoặc không có giá trị mới | Kiểm tra `Overview`, tiến trình Collector, `Connections`, credentials, Site và nguồn còn phát dữ liệu | Timestamp tiến và tín hiệu hiển thị đúng chất lượng |
| Đọc mẫu thành công nhưng mapping lỗi | Đối chiếu JSONPath với payload mẫu, kiểm tra object/array, kiểu trường và đơn vị | Mapping trả đúng giá trị mẫu trước khi bật thu thập |
| Có latest nhưng biểu đồ lịch sử trống | Kiểm tra mode, thời gian, retention, trạng thái ghi và binding; với `On change`, tạo thay đổi hợp lệ | Quan sát được mẫu mới nằm trong khung giờ đã chọn |
| Edge không gửi dù heartbeat còn | Kiểm tra các nguồn pause, policy kế thừa, quota, gap và `WAITING_METADATA` | Nguyên nhân cụ thể được xử lý, backlog tiến khi policy cho phép |
| Preview hiện `—` hoặc Center thiếu đoạn | Đối chiếu job, ACK, retained range, replicated range và gap; chỉ yêu cầu repair nếu Edge còn lịch sử | Historian ở Center thể hiện mức phủ thực tế, không tự lấp giá trị thiếu |
| Console báo CSP lúc kéo widget | Một cảnh báo chèn style đã được ghi nhận từ `react-draggable`; kiểm tra riêng khả năng kéo/lưu và lỗi mạng | Giữ CSP hiện tại; ghi nhận lỗi tái hiện nếu thao tác thực sự hỏng |
| Cần xoá toàn bộ telemetry để chạy lại từ đầu | Không còn nút `Revert To Zero`: endpoint cũ trả `410` vĩnh viễn. Reset chọn lọc qua `POST /api/v1/admin/telemetry-reset` (preview trước), yêu cầu gõ đúng `CLEAR TELEMETRY` **và** mật khẩu Administrator hiện tại; chưa có nút tương ứng trên Web Console | Chỉ dùng khi thật sự muốn xoá dữ liệu đã ghi; sao lưu trước và xác nhận phạm vi trong preview. Không gọi để "thử" |
| Tất cả Connection đột nhiên `DEGRADED`/`TIMEOUT` dù máy host vẫn ping và mở được cổng thiết bị | Soi bảng route **bên trong VM Docker**: `docker run --rm --network host <image> cat /proc/net/route`, rồi `docker network ls`. Tìm network Docker có subnet **trùm lên LAN nhà máy** (ví dụ `192.168.0.0/20` trùm `192.168.2.0/24`): gói tin tới thiết bị bị đẩy vào bridge đó thay vì ra gateway | Xoá/đổi subnet network trùng (`docker network rm <tên>`), rồi kiểm tra lại cổng 443/1883/502/4840 từ trong container. Kết nối trở lại `HEALTHY` ngay sau đó |

Xem Phần VII của [tài liệu kỹ thuật](../docs/README.md) để phân biệt các kiểm tra cục bộ, bằng chứng từ database thật và các kịch bản hai node chưa xác minh.

<a id="9-cài-đặt-bằng-bộ-cài-offline"></a>
<a id="online-install"></a>

## 9. Cài đặt lần đầu bằng bộ cài online

Phần này dành cho lần cài đầu trên máy đích x64 có Internet. Chọn `FactoriX-IIoT-Platform-<version>-windows-x64.zip` hoặc `FactoriX-IIoT-Platform-<version>-linux-x64.zip` và `.zip.sha256` đúng tên. Hai tên có cùng payload và SHA-256, gồm launcher native cho cả hai hệ. Cần Docker Engine + Compose v2 (Linux) hoặc Docker Desktop ở chế độ Linux containers (Windows).

> Bộ cài online mới có Agent cập nhật riêng cho từng máy. Bản cũ từ commit `ef5e46b` cũng mang số 1.0.0 nhưng không hỗ trợ OTA. Không dùng chức năng Repair để đổi hai bản này cho nhau. Giữ ZIP gốc và đối chiếu SHA-256 trước khi thao tác.

Trong lúc cài cập nhật, trình duyệt có thể tạm mất kết nối. Đợi ứng dụng kết nối lại, mở **Administration → Software Updates** và kiểm tra phiên bản đã cài. Nếu Agent ngoại tuyến, mở FactoriX Manager trên máy đang chạy bản cài đó. Khi có cảnh báo cần phục hồi thủ công, hãy giữ nguyên dữ liệu và nhật ký để kiểm tra. Không tự xóa nhật ký hoặc ép ứng dụng quay về phiên bản cũ.

Trong Setup hoặc FactoriX Manager, chọn đúng bản cài và bấm **Continue setup** để tạo quản trị viên. Không cần chép mã thiết lập. Dùng kết nối local-only hoặc HTTPS đã xác minh và lưu mật khẩu an toàn.

### 9.1 Kiểm tra gói trước khi chạy

**Mục đích:** chắc chắn gói không bị hỏng trên đường copy. **Thao tác:** trên Windows, `Get-FileHash -Algorithm SHA256 .\FactoriX-IIoT-Platform-<version>-windows-x64.zip`; trên Linux, `sha256sum -c FactoriX-IIoT-Platform-<version>-linux-x64.zip.sha256`. So sánh với giá trị trong tệp `.zip.sha256`. **Kết quả:** hai giá trị trùng nhau; nếu khác, tải lại gói, không giải nén tiếp.

Dùng đúng tên file/checksum của bản bạn tải, không lấy ví dụ cũ. Giải nén vào thư mục ghi được. Trong thư mục đó có `Setup-Windows.exe`, `setup-windows.cmd`, `setup-linux.sh`, `bin/factorixctl-linux-amd64`, `deployment/`, `release/`, `images/` và `licenses/`. Không sửa `release/SHA256SUMS.txt`: bộ cài từ chối package có checksum sai. Khi xác nhận cài, ba image chính thức được tải và kiểm manifest/config/platform trước khi dùng; lỗi tải trước khi tạo dữ liệu sẽ dừng sạch, còn gián đoạn sau khi đã tạo tài nguyên phải chạy lại/resume đúng ZIP cũ và đúng instance.

### 9.2 Windows

**Mục đích:** cài một instance mới. **Thao tác:** bấm `setup-windows.cmd` (hoặc chạy `Setup-Windows.exe`). Wizard mở trên `127.0.0.1` ở cổng tạm, kiểm tra host/Docker/dung lượng/mạng/package trước khi cho phép cài.

Nếu muốn chạy không giao diện:

```powershell
.\Setup-Windows.exe preflight --package "$PWD" --json
.\Setup-Windows.exe setup --package "$PWD" --non-interactive --access-mode local_only
```

**Kết quả:** khi các kiểm tra hợp lệ và bạn xác nhận kế hoạch, Setup tải ba image chính thức, tạo project riêng gồm bốn container, chờ dịch vụ khỏe, chạy migration bằng quyền riêng rồi mở bàn giao; preflight không tự kéo image hay tạo tài nguyên. Ứng dụng có thể phục vụ `http://localhost:8080` nếu cổng trống và cấu hình phù hợp, hoặc URL/cổng khác do wizard báo. Instance mới ở trạng thái `AWAITING_FIRST_RUN`; trong Setup/Manager, chọn instance và bấm **Continue setup**, sau đó chọn vai **Edge** hoặc **Center** và tạo administrator. Không nhập tay Setup code trong luồng này. Nếu preflight còn mục `STOP`, sửa đúng mục đó rồi chạy lại; mã thoát `2` nghĩa là đang bị chặn, `4` nghĩa là chưa chứng minh được tình trạng cài đặt.

EXE chưa ký, nên Windows có thể hiển thị cảnh báo SmartScreen; làm theo chính sách IT và không bỏ qua xác minh nguồn/file bằng cách tắt bảo vệ. Khóa ký OTA không thay chữ ký Authenticode. Nếu mạng doanh nghiệp dùng proxy, cấu hình `NO_PROXY` cho loopback và địa chỉ LAN liên quan theo chính sách IT, không tắt xác minh TLS.

Khi ứng dụng khởi động, Docker Desktop có thể hỏi quyền chia sẻ nhiều lần. Chỉ xác nhận thư mục `update-control`, tệp `update-secret` và năm tệp trong `runtime-secrets` thuộc đúng bản cài. Nếu quá thời gian chờ, kiểm tra các yêu cầu đang mở và nhật ký cài đặt trước khi thử lại.

### 9.3 Linux, kể cả máy không có màn hình

```sh
chmod +x setup-linux.sh bin/factorixctl-linux-amd64
./setup-linux.sh --package "$PWD"
# hoặc trực tiếp
./bin/factorixctl-linux-amd64 preflight --package "$PWD" --json
./bin/factorixctl-linux-amd64 setup --package "$PWD" --non-interactive --access-mode local_only
```

Wizard chỉ nghe trên loopback và in sẵn dòng tunnel, dạng:

```sh
ssh -N -L 41xxx:127.0.0.1:41xxx <user>@<host>
```

Mở `http://127.0.0.1:41xxx` trên máy bạn sau khi chạy lệnh đó. Không mở cổng wizard ra LAN và không dùng reverse proxy cho phiên cài đặt: wizard từ chối `Host` lạ và `Origin` khác chính xác nên một proxy sẽ làm hỏng phiên.

### 9.4 Chế độ truy cập: local, LAN HTTPS và cảnh báo HTTP LAN

- **`local_only` (mặc định):** chỉ loopback, `http://127.0.0.1:<port>`, cookie không yêu cầu `Secure`.
- **`lan_https`:** mở HTTPS trên cổng LAN; cần `--lan-host` và `--lan-ip`. Chứng chỉ là self-signed, nên máy client phải tin chứng chỉ đó (import CA/cert vào trust store) trước khi mở Console; đừng tắt kiểm tra chứng chỉ trên trình duyệt.
- **`lan_http_advanced`:** HTTP không mã hóa cho mục đích demo, chỉ khi bạn chủ động bật `--allow-lan-http-demo` và hiểu rằng mật khẩu, session và dữ liệu đi trên mạng dạng rõ. Không dùng cho môi trường sản xuất.

Cổng mặc định: HTTP `8080–8179`, HTTPS `8443–8542`. Bộ cài chọn cổng trống trong khoảng đó, bỏ qua cổng đang được Docker công bố, và báo hết cổng thay vì nhảy ra ngoài khoảng. Chỉ cổng của app được công bố; PostgreSQL, RabbitMQ và TDengine không lộ ra mạng.

## 10. Manager: vận hành, dung lượng và gỡ cài đặt

Dùng Manager đã cài: `%LOCALAPPDATA%\FactoriX\bin\factorixctl.exe` trên Windows và `${XDG_DATA_HOME:-$HOME/.local/share}/factorix/bin/factorixctl` trên Linux. Manager vẫn chạy sau khi xóa thư mục giải nén; giữ ZIP gốc để repair hoặc resume khi được yêu cầu. Không sửa tay Compose. Ví dụ Linux dưới đây dùng Manager đã cài.

```sh
manager="${XDG_DATA_HOME:-$HOME/.local/share}/factorix/bin/factorixctl"
"$manager" status                       # liệt kê instance và tài nguyên chưa quản lý
"$manager" status --instance <uuid>
"$manager" doctor --instance <uuid>     # kiểm tra và verify
"$manager" repair --instance <uuid> --package "$PWD"
"$manager" resume --instance <uuid> --package "$PWD"
"$manager" storage --instance <uuid>
"$manager" cleanup --instance <uuid> --dry-run
"$manager" uninstall --instance <uuid> --keep-data --yes
```

- **Dung lượng:** `storage` hiển thị mức dùng của Docker daemon, nhưng các trường `estimated_reclaimable`, `docker_logical_reclaimed`, `host_free_space_delta` đang là `null` kèm ghi chú. Đó là chủ ý: chưa có ứng viên dọn dẹp an toàn nên không có con số ước lượng nào được đưa ra. Đừng đọc dung lượng image là dung lượng sẽ được giải phóng.
- **Cleanup:** hiện trả `NO_ELIGIBLE_RESOURCES` và không xóa gì, kể cả khi không dùng `--dry-run`. Không có `docker system prune`, `docker volume prune` hay xóa image trong công cụ này.
- **Giữ dữ liệu (mặc định):** dùng `--keep-data --yes` để thực thi không tương tác; nếu thiếu `--yes`, CLI chỉ xem trước. Khi thực thi, container và network bị gỡ, năm volume còn nguyên, trạng thái `REMOVED_RUNTIME_DATA_PRESERVED`. Cài lại/repair trên cùng dữ liệu là con đường đúng.
- **Xóa dữ liệu:** cần cả ba, nếu thiếu một cái thì lệnh chỉ in kế hoạch:

```sh
"$manager" uninstall --instance <uuid> \
  --delete-data --confirm-delete "DELETE FACTORIX" --yes
```

  Kế hoạch bị chặn khi network hoặc volume còn attachment lạ. Phản hồi luôn ghi `secure_erase: false`: xóa volume không ghi đè ổ đĩa, nên không được coi là xóa an toàn.
- **Gián đoạn:** nếu mất kết nối giữa chừng, chạy lại đúng thao tác (`resume` cho install, cùng chế độ cho uninstall). Một uninstall dở dang sẽ chặn các thao tác khác cho tới khi hoàn tất đúng chế độ đã xác nhận.
<a id="software-updates"></a>

### Cập nhật ứng dụng

**Từ 1.1.0 hoặc 1.1.1 lên 1.1.2.** Các phiên bản này dùng cùng cấu trúc dữ liệu. Kiểm tra từng máy, bắt đầu ở Center rồi lần lượt từng Edge. Tài khoản quản trị Center không thay bạn xác nhận trên Edge. Trước mỗi lần cập nhật, lưu công việc ở những tab khác và ghi nhận trạng thái tín hiệu, liên kết và hàng đợi.

Nếu **Installed version** khác **Running image**, kết quả kiểm tra chỉ áp dụng cho bản đã cài. Dừng thao tác và mở Manager trên máy chủ để kiểm tra đúng bản cài. Không dùng ZIP khác để Repair, không thay image bằng tay và không xóa dữ liệu của Agent. Máy đã thay image ngoài Manager cần người quản trị xác minh lại gói gốc và dữ liệu trước khi tiếp tục.

Nếu máy từng cập nhật ứng dụng, dịch vụ lưu trữ có thể còn mang nhãn phiên bản ban đầu. Agent trước 1.1.2 có thể dừng trước khi khởi động lại ứng dụng. Hãy [cập nhật Agent](#agent-maintenance) khi kênh đang cung cấp phiên bản mới. Không sửa nhãn thủ công.

1. Đăng nhập quản trị viên trên đúng máy cần cập nhật. Mở **Administration → Software Updates**. So sánh **Installed version** và commit với hồ sơ cài đặt. Mỗi Edge và Center có quyết định riêng.
2. Bấm **Refresh status** để đọc trạng thái Agent. **Check for updates** yêu cầu Agent kiểm tra kênh đã ký. Cài đặt không được quản lý sẽ hiện **Unmanaged installation**. Nếu Agent ngoại tuyến, kiểm tra FactoriX Manager trên máy chủ.
   Khi mở, Manager thử khởi động lại từng Agent đã đăng ký. Nếu một Agent không khởi động được, bạn vẫn có thể mở Manager để sửa bản cài.
3. Khi có bản tương thích, xem phiên bản đích và ghi chú. Chọn thời gian cho phép tạm ngừng giao diện và thu thập. Bấm **Install update** rồi **Confirm downtime and install**. Hủy nếu kế hoạch đã đổi hoặc chưa được phép gián đoạn.
4. Agent tải image trước khi dừng app. Trong lúc ứng dụng khởi động lại, xem tiến độ trong Manager. Khi kết nối lại, tải lại tab để nhận giao diện mới. Nếu có nút **Reload console**, bạn có thể dùng nút đó. Kiểm tra phiên bản, đăng nhập, số tín hiệu Good, dữ liệu lịch sử và **Edge Instances**. Kiểm tra từng máy trước khi tiếp tục máy kế tiếp.
5. Nếu tab dừng ở bước cài, mở lại **Software Updates** và bấm **Refresh status** trước khi thử thao tác khác. Nếu không xác minh được kênh, kiểm tra kết nối, đồng hồ và hạn metadata với người quản lý phát hành. Nếu Agent báo đã phục hồi, kiểm phiên bản cũ. Nếu yêu cầu phục hồi thủ công, giữ nguyên nhật ký, dữ liệu và bộ cài gốc. Không xóa volume, chạy dọn Docker hay gửi lại lệnh cài liên tục.

<a id="agent-maintenance"></a>

#### Bảo trì Agent trên máy chủ

Người quản trị máy chủ thực hiện một lần với tài khoản đã cài FactoriX. Cập nhật trên web chỉ thay ứng dụng. Nếu bạn vừa cài mới 1.1.2, bỏ qua bước bảo trì này.

1. Mở **Software Updates** và bấm **Check for updates**. Chờ kiểm tra xong, đối chiếu bản đích. Nếu đang cài, đang phục hồi hoặc không có bản mới, dừng tại đây.
2. [Tải và kiểm tra ZIP](#online-install) của đúng bản đích từ 1.1.2 trở lên. Giải nén vào thư mục riêng. Không chạy cài đặt mới hoặc Repair. Giữ Docker hoạt động, đóng các thao tác Manager khác.
3. Trong thư mục vừa giải nén, dùng lệnh đầu để tìm trường `instance` đúng theo tên và cổng của máy cần nâng cấp. Thay `UUID` trong lệnh thứ hai bằng giá trị đó. Chọn đúng một hệ điều hành.

**Windows · PowerShell**

```powershell
.\Setup-Windows.exe --json status
.\Setup-Windows.exe --json update refresh-agent --instance UUID
```

**Linux · Terminal**

```sh
chmod +x bin/factorixctl-linux-amd64
./bin/factorixctl-linux-amd64 --json status
./bin/factorixctl-linux-amd64 --json update refresh-agent --instance UUID
```

Kiểm tra `agent_version` bằng phiên bản đích và `application_version` vẫn là phiên bản cũ. Quay lại **Software Updates** và bấm **Check for updates** lần nữa trước khi chọn **Install update**. Lệnh chỉ thay Agent đã đăng ký của một máy, giữ nguyên Manager, ứng dụng và dữ liệu. Nếu bị từ chối, kiểm tra đúng ZIP, quyền truy cập kênh và tình trạng Agent trong Manager. Không tự xóa đăng ký hoặc sửa tệp xác minh.

Trước khi xác nhận chuyển phiên bản, Agent chỉ tự quay lui khi kiểm tra được bản mới vẫn bị chặn ghi. Nếu không xác nhận được, giữ nguyên nhật ký và mở Manager để phục hồi thủ công.

Bản cập nhật chỉ thay ứng dụng với điều kiện cấu trúc dữ liệu tương thích. Các mẫu thiết bị phát ra trong thời gian gián đoạn có thể bị thiếu nếu nguồn không lưu đệm.

Xem Phần IX của [tài liệu kỹ thuật](../docs/README.md) để đọc hợp đồng gói phân phối, manifest và quy trình phát hành.

<a id="11-build-lại-bộ-cài-offline-sau-khi-sửa-ứng-dụng"></a>
<a id="rebuild-installer"></a>

## 11. Build lại bộ cài online sau khi sửa ứng dụng

Đây là công việc của kỹ sư phát triển, không phải bước cài đặt của người dùng. Xem [runbook Build Installer](../harness/runbooks/installer-release.md#2-build-và-kiểm-tra) để chọn SHA, build, xác minh và xuất bộ cài. Chỉ những gói online không hỗ trợ OTA và đáp ứng điều kiện trong runbook mới được dựng lại cùng phiên bản. Gói dựng lại có mã nhận dạng khác. Hãy dùng đúng gói ban đầu để sửa hoặc tiếp tục một cài đặt đã bắt đầu. Nếu chỉ cài hoặc vận hành, quay về [cài online](#online-install) và [Manager](#10-manager-vận-hành-dung-lượng-và-gỡ-cài-đặt).

## Khởi động và chuyển quyền thu thập trên Edge

- Sau khi giành khóa PostgreSQL, Edge chờ 5 giây và kiểm tra lại trước khi đọc thiết bị. Khoảng chờ áp dụng khi khởi động và nhận lại khóa. Các lần kiểm tra định kỳ khi còn giữ khóa không bị chậm thêm. Hãy tính cả thời gian này khi đặt giới hạn khởi động.
- Dùng `FACTORIX_ACQUISITION_TAKEOVER_POLICY=always` trên mọi tiến trình dự phòng. Đây là mặc định mới. Đặt `FACTORIX_ACQUISITION_TAKEOVER_DELAY_S` từ 1 đến 60 giây. Thiết lập cũ `contended` hoặc đặt riêng 0 giây có thể gây đọc chồng khi chia mạng. Chỉ dùng khi đã cô lập tác nhân cũ. Chọn rõ `always` với 0 giây sẽ ngăn khởi động.
- Nếu thiết bị chỉ cho phép một tiến trình điều khiển, cần bảo đảm loại trừ tại thiết bị hoặc gateway. Chờ theo thời gian không bảo đảm độc quyền. Center không chạy tác nhân đọc thiết bị.
