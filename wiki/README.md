# FactoriX IIoT Platform — Tài liệu Wiki Vận hành & Sử dụng Toàn diện

> **Phiên bản phát hành:** Commercial Release (`FactoriX 1.0.0` · Edge & Center Multi-Node)  
> **Ngôn ngữ & Quy ước:** Tiếng Việt chuyên ngành IIoT, giữ nguyên tên nút, nhãn, trạng thái và thuật ngữ giao diện Tiếng Anh để người dùng đối chiếu chính xác `1:1` trên màn hình.  
> **Đối tượng sử dụng:** Kỹ sư OT/PLC, Kỹ sư tự động hóa, Kỹ sư dữ liệu công nghiệp, Vận hành viên nhà máy và Quản trị viên hệ thống lần đầu sử dụng FactoriX.

---

## Mục lục (Table of Contents)

- [Tổng quan & Kiến trúc hệ thống](#tổng-quan--kiến-trúc-hệ-thống)
  - [Sơ đồ kiến trúc tổng thể (OT → Edge → Center)](#sơ-đồ-kiến-trúc-tổng-thể-ot--edge--center)
  - [Quy trình Quickstart 6 bước cho người mới](#quy-trình-quickstart-6-bước-cho-người-mới)
  - [Bản đồ 7 Navigation chính & 4 phân hệ Coming soon](#bản-đồ-7-navigation-chính--4-phân-hệ-coming-soon)
  - [Hệ thống tham chiếu chuẩn trong tài liệu](#hệ-thống-tham-chiếu-chuẩn-trong-tài-liệu)
- [Chương 1 — Cài đặt ban đầu, Đăng nhập & Global Shell](#chương-1--cài-đặt-ban-đầu-đăng-nhập--global-shell)
  - [1.1 Initial Setup Wizard (`/setup`): Chọn vai trò Edge vs Center](#11-initial-setup-wizard-setup-chọn-vai-trò-edge-vs-center)
  - [1.2 Đăng nhập (`/login`) & Bảo mật phiên làm việc](#12-đăng-nhập-login--bảo-mật-phiên-làm-việc)
  - [1.3 Thanh công cụ trên cùng (Topbar), Tìm kiếm toàn cục (`Ctrl+K`) & Account Menu](#13-thanh-công-cụ-trên-cùng-topbar-tìm-kiếm-toàn-cục-ctrlk--account-menu)
  - [1.4 `Revert To Zero` (Khôi phục trạng thái ban đầu)](#14-revert-to-zero-khôi-phục-trạng-thái-ban-đầu)
- [Chương 2 — Navigation 1: `Overview` (`/overview`)](#chương-2--navigation-1-overview-overview)
  - [2.1 Bốn thẻ KPI tổng hợp & Checklist khởi tạo](#21-bốn-thẻ-kpi-tổng-hợp--checklist-khởi-tạo)
  - [2.2 Panel `Data collection` & `Data quality` (7 trạng thái chất lượng tín hiệu)](#22-panel-data-collection--data-quality-7-trạng-thái-chất-lượng-tín-hiệu)
  - [2.3 Panel `Latest values` & `Recent activity`](#23-panel-latest-values--recent-activity)
  - [2.4 Khác biệt giữa `Edge` và `Center` trên `Overview`](#24-khác-biệt-giữa-edge-và-center-trên-overview)
- [Chương 3 — Navigation 2: `Factory Model`](#chương-3--navigation-2-factory-model)
  - [3.1 Cây phân cấp chuẩn ISA-95 & Danh mục 16 Resources thực tế](#31-cây-phân-cấp-chuẩn-isa-95--danh-mục-16-resources-thực-tế)
  - [3.2 `Hierarchy Structure` (`/factory/structure`) — Chi tiết từng panel & thao tác CRUD](#32-hierarchy-structure-factorystructure--chi-tiết-từng-panel--thao-tác-crud)
  - [3.3 `Knowledge Graph` (`/factory/graph`) — Khám phá quan hệ trực quan](#33-knowledge-graph-factorygraph--khám-phá-quan-hệ-trực-quan)
- [Chương 4 — Navigation 3: `Data Collector`](#chương-4--navigation-3-data-collector)
  - [4.1 `Connections` (`/collector/connections`) — Chi tiết 5 giao thức công nghiệp](#41-connections-collectorconnections--chi-tiết-5-giao-thức-công-nghiệp)
  - [4.2 `Add Data Wizard` (`/collector/add-data`) — 5 bước kết nối nguồn dữ liệu](#42-add-data-wizard-collectoradd-data--5-bước-kết-nối-nguồn-dữ-liệu)
  - [4.3 `Signals` (`/collector/signals`) — Danh mục 336 Signals, `Signal Inspector` & Bulk Edit](#43-signals-collectorsignals--danh-mục-336-signals-signal-inspector--bulk-edit)
- [Chương 5 — Navigation 4: `Data Models` (`/models`)](#chương-5--navigation-4-data-models-models)
  - [5.1 Catalog Data Models, Bộ lọc & Thao tác hàng loạt](#51-catalog-data-models-bộ-lọc--thao-tác-hàng-loạt)
  - [5.2 `Model View` (`Live body`, `Recent snapshots`, `Fields`, `Targets`)](#52-model-view-live-body-recent-snapshots-fields-targets)
  - [5.3 `Model Wizard` (3 bước) & `BodyTable`](#53-model-wizard-3-bước--bodytable)
  - [5.4 Ngôn ngữ `Rule Editor` (Đầy đủ 53 hàm tính toán & bộ lọc trạng thái)](#54-ngôn-ngữ-rule-editor-đầy-đủ-53-hàm-tính-toán--bộ-lọc-trạng-thái)
  - [5.5 Nhân bản hàng loạt (`Duplicate` & `Duplicate to machines`)](#55-nhân-bản-hàng-loạt-duplicate--duplicate-to-machines)
- [Chương 6 — Navigation 5: `Historian & Storage`](#chương-6--navigation-5-historian--storage)
  - [6.1 Kiến trúc lưu trữ kép: TDengine vs PostgreSQL](#61-kiến-trúc-lưu-trữ-kép-tdengine-vs-postgresql)
  - [6.2 `Storage Management` — Chế độ `TDengine` (`/historian/storage`)](#62-storage-management--chế-độ-tdengine-historianstorage)
  - [6.3 `Storage Management` — Chế độ `PostgreSQL (read-only)`](#63-storage-management--chế-độ-postgresql-read-only)
  - [6.4 `Historian` (`/historian/historian`) — 3 Mode, `Series Picker` & 4 Tab phân tích](#64-historian-historianhistorian--3-mode-series-picker--4-tab-phân-tích)
- [Chương 7 — Navigation 6: `Dashboard` (`/dashboards`) — Hướng dẫn Chuyên sâu](#chương-7--navigation-6-dashboard-dashboards--hướng-dẫn-chuyên-sâu)
  - [7.1 Quản lý danh sách Dashboard & Chế độ xem (`Dashboard View` / `Kiosk`)](#71-quản-lý-danh-sách-dashboard--chế-độ-xem-dashboard-view--kiosk)
  - [7.2 Giải thích chi tiết TẤT CẢ 9 Live Dashboards hiện có (85 Widgets + 13 Canvas Objects)](#72-giải-thích-chi-tiết-tất-cả-9-live-dashboards-hiện-có-85-widgets--13-canvas-objects)
  - [7.3 Hướng dẫn `Dashboard Studio` (`/edit`) — Grid v1 & Canvas v2](#73-hướng-dẫn-dashboard-studio-edit--grid-v1--canvas-v2)
  - [7.4 Từ điển đầy đủ 49 Loại Widget (8 nhóm)](#74-từ-điển-đầy-đủ-49-loại-widget-8-nhóm)
  - [7.5 Thư viện đầy đủ 61 Industrial SVG Symbols (11 nhóm)](#75-thư-viện-đầy-đủ-61-industrial-svg-symbols-11-nhóm)
- [Chương 8 — Navigation 7: `Edge` & Chế độ `Center` (Multi-Node Enterprise)](#chương-8--navigation-7-edge--chế-độ-center-multi-node-enterprise)
  - [8.1 Luồng ghép nối & đồng bộ Edge ↔ Center (TLS Pinning & Dual ACK)](#81-luồng-ghép-nối--đồng-bộ-edge--center-tls-pinning--dual-ack)
  - [8.2 Giao diện `Edge` trên thiết bị Edge (`Center Connection`, `Synchronization`, `Sync Health`)](#82-giao-diện-edge-trên-thiết-bị-edge-center-connection-synchronization-sync-health)
  - [8.3 Giao diện `Center` trên máy chủ trung tâm (`Edge Instances`, `Edge Detail`, Mounted Read-Only, Cross-Edge)](#83-giao-diện-center-trên-máy-chủ-trung-tâm-edge-instances-edge-detail-mounted-read-only-cross-edge)
- [Chương 9 — Các phân hệ `Coming soon`](#chương-9--các-phân-hệ-coming-soon)
- [Chương 10 — Quy trình vận hành chuẩn, Xử lý sự cố, Phím tắt & Bảng thuật ngữ](#chương-10--quy-trình-vận-hành-chuẩn-xử-lý-sự-cố-phím-tắt--bảng-thuật-ngữ)

---

## Tổng quan & Kiến trúc hệ thống

**FactoriX IIoT Platform** là nền tảng thu thập, chuẩn hóa, mô hình hóa, lưu trữ chuỗi thời gian (time-series) và trực quan hóa dữ liệu công nghiệp hợp nhất. Hệ thống hỗ trợ hai vai trò triển khai:

1. **Edge Node (`Edge`)**: Triển khai trực tiếp tại nhà máy/xưởng. Kết nối thiết bị OT (`HTTP`, `MQTT`, `Modbus TCP`, `OPC UA`, `WebSocket`), chuẩn hóa thành **Signals**, chạy **Data Models** cục bộ, ghi lịch sử tốc độ cao vào **TDengine** + metadata vào **PostgreSQL**, hiển thị **Dashboards** thời gian thực và sẵn sàng đồng bộ lên **Center**.
2. **Center Node (`Center`)**: Triển khai tại trung tâm doanh nghiệp. Không thu thập OT trực tiếp; tiếp nhận dữ liệu nhân bản (Store-and-Forward) từ nhiều **Edge** qua kênh TLS có ghim chứng chỉ (SHA-256 pinning), mount cây tài sản/tín hiệu dưới dạng Read-Only và cho phép xây dựng **Data Models**, **Historian**, **Dashboards** liên nhà máy (Cross-Edge).

### Sơ đồ kiến trúc tổng thể (OT → Edge → Center)

```mermaid
flowchart LR
  subgraph OT["Tầng Thiết bị OT (Field Devices)"]
    PLC["Modbus TCP PLC"]
    OPC["OPC UA Server"]
    MQTT["MQTT Broker"]
    API["HTTP / WebSocket"]
  end

  subgraph EDGE["FactoriX Edge Appliance"]
    ACQ["Acquisition Collector"]
    RMQ["RabbitMQ Message Bus"]
    ENG["Normalizer & Data Model Engine"]
    TD["TDengine (Time-Series DB)"]
    PG["PostgreSQL (Metadata & Config)"]
    UIE["Edge Web UI & Dashboards"]
  end

  subgraph CENTER["FactoriX Center Node (Multi-Site)"]
    REP["TLS-Pinned Replication Receiver"]
    MNT["Mounted Read-Only Catalog"]
    UIC["Cross-Edge Dashboards & Historian"]
  end

  PLC --> ACQ
  OPC --> ACQ
  MQTT --> ACQ
  API --> ACQ
  ACQ --> RMQ
  RMQ --> ENG
  ENG --> TD
  ENG --> PG
  TD --> UIE
  PG --> UIE
  EDGE -->|"Store-and-Forward + Dual ACK (mTLS/Pinning)"| REP
  REP --> MNT
  MNT --> UIC
```

### Quy trình Quickstart 6 bước cho người mới

Nếu bạn lần đầu mở FactoriX, hãy đi đúng theo trình tự 6 bước dưới đây để thiết lập hệ thống từ đầu tới cuối:

```mermaid
flowchart TD
  S1["Bước 1: Factory Model\nTạo cây tài sản Site -> Area -> Line -> Machine"]
  S2["Bước 2: Data Collector -> Add Data\nKết nối PLC/OPC UA/MQTT/HTTP và ánh xạ Signals"]
  S3["Bước 3: Data Collector -> Signals\nKiểm tra chất lượng Good và giá trị live"]
  S4["Bước 4: Data Models\nTạo JSON body chuẩn hóa hoặc công thức tính toán"]
  S5["Bước 5: Historian & Storage\nCấu hình Supertable/Subtable TDengine và xem Trend"]
  S6["Bước 6: Dashboard\nThiết kế Grid v1 hoặc Mimic Canvas v2 và Publish"]
  S7["Tùy chọn Bước 7: Edge\nGhép nối Edge với Center để đồng bộ liên nhà máy"]

  S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7
```

### Bản đồ 7 Navigation chính & 4 phân hệ Coming soon

Thanh điều hướng bên trái (Sidebar) tổ chức toàn bộ nền tảng thành **7 Navigation chính** (bao gồm cả mục cha và mục con) cùng nhóm **Coming soon**:

| STT | Navigation cha | Navigation con | Đường dẫn (Route) | Chức năng cốt lõi |
| :--- | :--- | :--- | :--- | :--- |
| **1** | **Overview** | *(Không có con)* | `/overview` | Toàn cảnh sức khỏe thu thập dữ liệu, KPI tài nguyên, chất lượng tín hiệu, giá trị mới nhất và nhật ký hoạt động |
| **2** | **Factory Model** | `Hierarchy Structure` | `/factory/structure` | Quản lý cây phân cấp nhà máy (Enterprise → Site → Area → Zone → Line → Machine) theo chuẩn ISA-95 |
| | | `Knowledge Graph` | `/factory/graph` | Đồ thị trực quan hóa mối quan hệ giữa tài sản, kết nối, tín hiệu và bảng lưu trữ |
| **3** | **Data Collector** | `Connections` | `/collector/connections` | Quản lý kết nối OT (`HTTP`, `MQTT`, `Modbus TCP`, `OPC UA`, `WebSocket`), kiểm tra kết nối & trạng thái |
| | | *(Wizard)* `Add Data` | `/collector/add-data` | Trình hướng dẫn 5 bước để thêm kết nối/tín hiệu mới và gắn vào tài sản |
| | | `Signals` | `/collector/signals` | Danh mục toàn bộ tín hiệu (`336 signals`), lọc theo cây tài sản, kiểm tra & chỉnh sửa hàng loạt |
| **4** | **Data Models** | *(Không có con)* | `/models` | Thiết kế cấu trúc JSON body động từ tín hiệu và 53 hàm tính toán theo chu kỳ lấy mẫu |
| **5** | **Historian & Storage** | `Storage Management` | `/historian/storage` | Quản lý vật lý `TDengine` (Database, Supertable, Subtable, Bindings, DDL) & `PostgreSQL (read-only)` Explorer |
| | | `Historian` | `/historian/historian` | Phân tích lịch sử chuỗi thời gian: `Trend`, `Compare`, `Statistics`, `Records`, `Events`, `Exports`, `Saved Views` |
| **6** | **Dashboard** | *(Không có con)* | `/dashboards` | Danh mục Dashboard, chế độ xem vận hành (`View`/`Kiosk`) và trình thiết kế `Dashboard Studio` (Grid v1 & Canvas v2) |
| **7** | **Edge** | *(Edge)* `Center Connection` / *(Center)* `Edge Instances` | `/edge/connection` / `/edge/instances` | Ghép nối Edge ↔ Center; quản lý danh sách Edge và chi tiết từng Edge trên Center |
| | | `Synchronization` | `/edge/sync` | Chính sách đồng bộ (`Policies`), tiến độ hàng đợi (`Progress`) và đồng bộ bù (`Backfill`) |
| | | `Sync Health` | `/edge/diagnostics` | Giám sát bảo mật TLS, cảnh báo kết nối, `Replication Gaps` và `Quarantined Records` |
| — | **Coming soon** | `Alarms & Events`, `Analytics`, `Reports`, `Administration` | `/future/*` | 4 phân hệ mở rộng chuẩn bị phát hành (hiển thị trang giới thiệu lộ trình) |

### Hệ thống tham chiếu chuẩn trong tài liệu

Các ảnh chụp và ví dụ trong tài liệu này được đối chiếu trực tiếp từ hệ thống nhà máy lắp ráp **TIPA / DongNai / Factory-1 / ASSY** đang vận hành thực tế:
- **Resources:** `16` tài sản (`1` Enterprise `TIPA`, `1` Site `DongNai`, `1` Area `Factory-1`, `1` Zone `ASSY`, `6` Lines `Assembly - AA10-01..06`, `6` Machines `AA10-01..AA10-06`).
- **Connections:** `5` kết nối OT trực tuyến (`HTTP`, `MQTT`, `Modbus TCP`, `OPC UA`, `WebSocket`), tất cả `HEALTHY`.
- **Signals:** `336` tín hiệu (`56` tín hiệu/máy × `6` máy), `336/336` `Good`.
- **Data Models:** `36` models đang chạy (`6` nhóm chức năng × `6` máy).
- **Storage Objects:** `331` đối tượng người dùng (`7` Supertables, `318` Subtables `ACTIVE`, `6` Subtables `PAUSED`) trong database `factorix_telemetry_main`.
- **Dashboards:** `9` Dashboard đã xuất bản (`85` widgets thuộc `49` loại + `13` Canvas v2 P&ID objects).

---

## Chương 1 — Cài đặt ban đầu, Đăng nhập & Global Shell

### 1.1 Initial Setup Wizard (`/setup`): Chọn vai trò Edge vs Center

Khi khởi động một máy chủ FactoriX hoàn toàn mới (chưa có tài khoản quản trị và chưa chốt vai trò), hệ thống tự động mở **Initial Setup Wizard** gồm 2 bước:

![Initial Setup Step 1](images/00-shell-auth/setup-step1-deployment-mode.png)

1. **Bước 1 (`Choose deployment mode`)**: Chọn vai trò **vĩnh viễn** của node này:
   - **Edge (`Default`)**: Thu thập trực tiếp tín hiệu OT, lưu trữ lịch sử cục bộ, chạy Data Models và xem Dashboard tại nhà máy. Có thể hoạt động độc lập không cần Center.
   - **Center (`Multi-site`)**: Ghép nối nhiều node Edge qua mạng LAN/WAN, nhận dữ liệu nhân bản và xây dựng Dashboard/Model liên nhà máy. *Lưu ý: Thu thập OT trực tiếp bị tắt trên Center.*
   - Nhấn **`Continue →`** để sang bước 2.
2. **Bước 2 (`Create your FactoriX account`)**:
   - Nhập **Workspace / Organization name** (ví dụ: `My Workspace`).
   - Nhập **Admin username** (`<username>`), **Display name** và **Password** (`<password>` — đáp ứng độ dài và độ phức tạp theo chính sách bảo mật).
   - Nhấn **`Create workspace & finish`** để hoàn tất và đăng nhập vào hệ thống.

### 1.2 Đăng nhập (`/login`) & Bảo mật phiên làm việc

![Login Page](images/00-shell-auth/login-page.png)

- Truy cập địa chỉ web của FactoriX (ví dụ `http://<host>:8080/login`).
- Nhập **`Username`** (`<username>`) và **`Password`** (`<password>`), sau đó nhấn **`Sign in`**.
- Hệ thống sử dụng cookie phiên `HttpOnly` và cơ chế chống dò mật khẩu (`login_throttle`). Nếu quên mật khẩu, nhấn liên kết quên mật khẩu (`/forgot-password`) và liên hệ quản trị viên để cấp mã đặt lại.

### 1.3 Thanh công cụ trên cùng (Topbar), Tìm kiếm toàn cục (`Ctrl+K`) & Account Menu

Thanh **Topbar** nằm cố định phía trên mọi màn hình và gồm 6 thành phần chính (từ trái sang phải):

1. **Breadcrumb ngữ cảnh**: Hiển thị chính xác vị trí trang hiện tại (ví dụ: `Data Collector > Connections`).
2. **Badge vai trò triển khai (`Edge` hoặc `Center`)**: Cho biết node hiện tại là `Edge` hay `Center`.
3. **Indicator `Collector: online` (chỉ có trên Edge)**: Chấm xanh nhấp nháy xác nhận tiến trình thu thập OT cục bộ đang chạy bình thường (nếu mất kết nối tới collector sẽ chuyển vàng/đỏ).
4. **Ô tìm kiếm toàn cục (`Search resources, signals, models...` | `Ctrl K`)**:
   - Nhấn trực tiếp vào thanh tìm kiếm hoặc bấm tổ hợp phím **`Ctrl + K`** (Windows/Linux) / **`Cmd + K`** (macOS) ở bất kỳ màn hình nào.
   - Cho phép tìm kiếm tức thì và nhảy thẳng tới **Resources**, **Connections**, **Signals**, **Data Models**, **Storage Objects (Databases/Supertables/Subtables)**, hoặc **Dashboards**.

![Global Search Ctrl+K](images/00-shell-auth/global-search-ctrl-k.png)

5. **Nút chuông thông báo**: Hiển thị thông báo hệ thống và trạng thái tác vụ nền.
6. **Account Menu (góc trên bên phải)**: Hiển thị tên hiển thị và vai trò (`Administrator`). Nhấn vào để mở menu đổi mật khẩu (`Change Password`), xem thông tin phiên bản (`About FactoriX`), hoặc đăng xuất (`Sign out`).

![Account Menu](images/00-shell-auth/account-menu.png)

> **Nhóm `Coming soon` ở cuối Sidebar:** Khi bấm vào một phân hệ sắp ra mắt như `Alarms & Events`, trang xem trước tính năng sẽ mở ra với mô tả lộ trình và nút quay về các phân hệ hiện có (ví dụ `Overview`) mà không gây lỗi điều hướng.

![Coming Soon Preview](images/00-shell-auth/coming-soon-preview.png)

### 1.4 `Revert To Zero` (Khôi phục trạng thái ban đầu)

Ở góc dưới bên trái Sidebar có nút **`Revert To Zero`**. Đây là chức năng **phá hủy dữ liệu (destructive)** dùng trong môi trường thử nghiệm/staging để xóa toàn bộ dữ liệu cấu hình và đưa hệ thống về màn hình Setup ban đầu.

![Revert To Zero Modal](images/00-shell-auth/revert-to-zero-modal.png)

- Khi bấm **`Revert To Zero`**, hộp thoại xác nhận yêu cầu nhập đúng cụm từ xác nhận mới kích hoạt nút xóa.
- **Cảnh báo:** Tuyệt đối không xác nhận thao tác này trên hệ thống đang chạy sản xuất (Production) nếu chưa sao lưu PostgreSQL và TDengine.

---

## Chương 2 — Navigation 1: `Overview` (`/overview`)

Trang **`Overview`** là màn hình điều phối trung tâm ngay sau khi đăng nhập, cho biết toàn hệ thống đang thu thập dữ liệu khỏe mạnh hay đang gặp nghẽn ở đâu.

![Overview 1440px](images/01-overview/overview-1440.png)

- **Nút hành động góc trên bên phải:**
  - **`Refresh`**: Tải lại ngay toàn bộ số liệu tổng quan và trạng thái collector.
  - **`+ Add data`** *(chỉ hiển thị trên Edge)*: Mở nhanh trình hướng dẫn 5 bước `/collector/add-data`.

### 2.1 Bốn thẻ KPI tổng hợp & Checklist khởi tạo

Khi hệ thống mới cài đặt chưa có dữ liệu, phía trên 4 thẻ KPI sẽ xuất hiện bảng **`Get started with FactoriX`** gồm 4 bước tiến độ (`1. Model your factory` → `2. Connect a data source` → `3. Bring the collector online` → `4. Receive good values`) và tự động ẩn khi hoàn thành cả 4 bước.

| Thẻ KPI | Ý nghĩa các con số hiển thị | Liên kết điều hướng |
| :--- | :--- | :--- |
| **RESOURCES** | Tổng số tài sản trong `Factory Model` (ví dụ `16`) và số lượng máy (`6 machines`) | `View hierarchy →` (`/factory/structure`) |
| **SIGNALS** | Số tín hiệu đạt chất lượng `Good` trên tổng số tín hiệu (`336 of 336 good` · `100% good quality`) | `View signals →` (`/collector/signals`) |
| **CONNECTIONS** | Số kết nối OT đang trực tuyến (`5 online` · `5 configured`) | `Manage →` (`/collector/connections`) |
| **DATA MODELS** | Tổng số Data Models đã định nghĩa và số model đang chạy (`36` · `Models defined · 36 running`) | `Model catalog →` (`/models`) |

### 2.2 Panel `Data collection` & `Data quality` (7 trạng thái chất lượng tín hiệu)

1. **Panel `Data collection`** *(bên trái)*:
   - Badge trạng thái góc phải: **`Collecting normally`** (xanh lá) khi mọi kết nối đang nhận dữ liệu ổn định.
   - **4 ô chỉ số chi tiết:**
     - `COLLECTORS ONLINE`: Tỷ lệ collector đang chạy (`1/1`).
     - `CONNECTIONS ONLINE`: Tỷ lệ kết nối OT đang trực tuyến (`5/5`).
     - `LAST DATA RECEIVED`: Thời gian trôi qua từ lần nhận gói dữ liệu gần nhất (ví dụ `4 s ago`).
     - `INGESTION RATE`: Tốc độ nạp dữ liệu hiện tại tính theo giá trị/phút (ví dụ `16536 values/min`).
   - Nút **`View connections`** mở nhanh `/collector/connections`.
2. **Panel `Data quality`** *(bên phải)*:
   - Biểu đồ vòng **Donut Chart** thống kê phân bố chất lượng của toàn bộ tín hiệu theo 7 trạng thái chuẩn của FactoriX:

| Trạng thái | Màu nhận diện | Ý nghĩa kỹ thuật |
| :--- | :--- | :--- |
| **`Good`** | Xanh lá (`#0DBA67`) | Tín hiệu đang nhận giá trị hợp lệ trong ngưỡng thời gian `Stale after` |
| **`Uncertain`** | Vàng (`#F59E0B`) | Thiết bị trả cờ không chắc chắn hoặc dữ liệu vượt biên cảnh báo nhẹ |
| **`Bad`** | Đỏ (`#EF4444`) | Lỗi đọc từ thiết bị OT, sai địa chỉ thanh ghi hoặc mất kết nối nguồn |
| **`Stale`** | Xám đậm (`#64748B`) | Không có giá trị mới vượt quá thời gian `Stale after`; đang giữ giá trị cũ |
| **`No data`** | Xám nhạt (`#94A3B8`) | Tín hiệu mới tạo, chưa từng nhận được bản ghi nào từ thiết bị |
| **`Paused`** | Xám xanh (`#A5B4C8`) | Kết nối hoặc tín hiệu đang tạm dừng thu thập có chủ đích |
| **`Disabled`** | Xám rất nhạt (`#CBD5E1`) | Tín hiệu đã bị vô hiệu hóa (`Disable`) |

### 2.3 Panel `Latest values` & `Recent activity`

- **`Latest values`**: Bảng hiển thị các tín hiệu vừa cập nhật gần nhất (`Signal`, `Resource`, `Value`, `Quality`, `Updated`). Nhấn `View all signals →` để sang `/collector/signals`.
- **`Recent activity`**: Nhật ký kiểm toán (Audit Log) các thao tác gần đây nhất trong hệ thống (tạo/sửa/lưu trữ tài sản, kết nối, dashboard, model) kèm thời gian tương đối.

### 2.4 Khác biệt giữa `Edge` và `Center` trên `Overview`

- Trên **`Edge`**: Hiển thị `Data collection` (Collector & OT connections cục bộ) và nút `+ Add data`.
- Trên **`Center`**: Không có thu thập OT cục bộ nên ẩn nút `+ Add data` và checklist collector; thay vào đó hiển thị panel **`Edge fleet summary`** (`EDGES ONLINE`, `OFFLINE / CATCH-UP`, `MIRRORED SIGNALS`, `PENDING INBOX`) kèm liên kết `Manage Edges →`.

---

## Chương 3 — Navigation 2: `Factory Model`

`Factory Model` định nghĩa ngữ cảnh vật lý của toàn bộ nhà máy (**"dữ liệu này đến từ máy nào, dây chuyền nào, xưởng nào"**) trước khi bạn gắn tín hiệu cảm biến vào đó. Navigation này gồm 2 mục con: `Hierarchy Structure` và `Knowledge Graph`.

### 3.1 Cây phân cấp chuẩn ISA-95 & Danh mục 16 Resources thực tế

```mermaid
flowchart TD
  E["Enterprise: TIPA (TIPA)"]
  S["Site: DongNai (DongNai)"]
  A["Area: Factory-1 (Factory-1)"]
  Z["Zone: ASSY (ASSY)"]
  L1["Line: Assembly - AA10-01 (A1)"]
  L2["Line: Assembly - AA10-02 (AB)"]
  L3["Line: Assembly - AA10-03 (A3)"]
  L4["Line: Assembly - AA10-04 (A4)"]
  L5["Line: Assembly - AA10-05 (MM)"]
  L6["Line: Assembly - AA10-06 (A6)"]
  M1["Machine: AA10-01 (56 signals)"]
  M2["Machine: AA10-02 (56 signals)"]
  M3["Machine: AA10-03 (56 signals)"]
  M4["Machine: AA10-04 (56 signals)"]
  M5["Machine: AA10-05 (56 signals)"]
  M6["Machine: AA10-06 (56 signals)"]

  E --> S --> A --> Z
  Z --> L1 --> M1
  Z --> L2 --> M2
  Z --> L3 --> M3
  Z --> L4 --> M4
  Z --> L5 --> M5
  Z --> L6 --> M6
```

### 3.2 `Hierarchy Structure` (`/factory/structure`) — Chi tiết từng panel & thao tác CRUD

![Hierarchy Structure](images/02-factory-model/hierarchy-structure-main.png)

- **Cột trái — Cây phân cấp tài sản (`Factory Hierarchy`):**
  - Hiển thị toàn bộ cây `Enterprise → Site → Area → Zone → Line → Machine`, kèm icon phân biệt cấp bậc, mã `Code` và chấm trạng thái dữ liệu.
  - **Phím tắt điều hướng bàn phím trên cây:**
    - `↑` / `↓` / `←` / `→`: Di chuyển lên/xuống, thu gọn/mở rộng nhánh.
    - `*`: Mở rộng toàn bộ các nút cùng cấp.
    - `F2`: Mở hộp thoại `Edit` tài sản đang chọn.
    - `Insert`: Mở hộp thoại `Add` tài sản con dưới tài sản đang chọn.
    - `Delete`: Mở hộp thoại `Archive` tài sản đang chọn.
- **Cột phải — Bảng chi tiết tài sản được chọn:**
  - **Header tài sản:** Tên tài sản, loại (`Enterprise`, `Site`, `Area`, `Zone`, `Line`, `Machine`), mã `Code`, badge trạng thái dữ liệu (`Good`, `No signals`), và 3 nút thao tác:
    - **`+ Add data`**: Nhảy thẳng sang `Add Data Wizard` với `resourceId` đã chọn sẵn.
    - **`Edit`**: Sửa tên, mã, mô tả và cặp thuộc tính `Key / Value`.
    - **`More ▾`**: Chứa **`Move…`** (chuyển sang node cha khác) và **`Archive…`** (lưu trữ an toàn, không làm mất lịch sử).
  - **Thẻ `Details`**: Liệt kê các thuộc tính metadata tùy biến của tài sản.
  - **Thẻ `Sub-units` / `Signals`**: Chuyển đổi xem các tài sản con bên dưới hoặc danh sách tín hiệu đang gắn trực tiếp vào tài sản này (kèm nút mở sang `/collector/signals`).
  - **Thẻ `Change history`**: Nhật ký các thay đổi (audit events) của riêng tài sản đó.

#### Hướng dẫn thao tác: Tạo, Sửa & Di chuyển tài sản (Click-by-Click)

1. **Thêm tài sản mới:** Bấm **`+ Add`** ở góc trên (hoặc chọn nút cha trên cây → **`+ Add under <tên>`**) → chọn **Type** (`Site`, `Area`, `Zone`, `Line`, `Machine`, ...) → nhập **Name** và **Code** → nhấn **`Save`**.

![Add Asset Modal](images/02-factory-model/hierarchy-add-asset.png)

2. **Chỉnh sửa thông tin & thuộc tính:** Chọn tài sản trên cây → bấm **`Edit`** → cập nhật thông tin hoặc thêm thuộc tính `Key / Value` (ví dụ `vendor`, `serial_no`, `rated_kw`) → nhấn **`Save`**.

![Edit Asset Modal](images/02-factory-model/hierarchy-edit-asset.png)

3. **Di chuyển hoặc Lưu trữ:** Bấm **`More ▾`** → chọn **`Move…`** để đổi node cha, hoặc **`Archive…`** để đưa vào kho lưu trữ (có thể xem lại khi bật bộ lọc Archived).

### 3.3 `Knowledge Graph` (`/factory/graph`) — Khám phá quan hệ trực quan

![Knowledge Graph Full](images/02-factory-model/knowledge-graph-full.png)

`Knowledge Graph` biểu diễn toàn bộ mô hình nhà máy dưới dạng đồ thị tương tác:
- **Thanh công cụ điều khiển:** `Fit View`, `Zoom In (+)`, `Zoom Out (-)`, tìm kiếm nhanh, và bộ lọc hiển thị theo loại thực thể (`Resources`, `Connections`, `Signals`, `Storage`).
- **Panel Inspector bên phải:** Khi bấm vào một node bất kỳ trên đồ thị, panel chi tiết hiện ra bên phải với thông tin đầy đủ (loại node, trạng thái, số lượng liên kết) và nút điều hướng sang `Hierarchy Structure` hoặc `Signals`.

![Knowledge Graph Inspector](images/02-factory-model/knowledge-graph-inspector.png)

---

## Chương 4 — Navigation 3: `Data Collector`

`Data Collector` quản lý việc kết nối tới thiết bị OT tại hiện trường, ánh xạ dữ liệu thành **Signals** và giám sát chất lượng đọc theo thời gian thực.

### 4.1 `Connections` (`/collector/connections`) — Chi tiết 5 giao thức công nghiệp

![Connections List](images/03-data-collector/connections-list.png)

- **5 Thẻ KPI lọc nhanh:** `TOTAL` (`5`), `CONNECTED` (`5`), `IDLE` (chưa có signal), `NEEDS ATTENTION` (lỗi/mất kết nối), `PAUSED` (tạm dừng).
- **Tìm kiếm & Bộ lọc giao thức:** `All`, `MQTT`, `Modbus TCP`, `OPC UA`, `HTTP`, `WebSocket`.
- **Nút `Test all shown (5)`:** Kiểm tra đồng loạt khả năng kết nối tới tất cả nguồn đang hiển thị.

#### Bảng tham chiếu 5 kết nối thực tế trên hệ thống

| Tên kết nối | Giao thức | Collector Site | Trạng thái | Vai trò |
| :--- | :--- | :--- | :--- | :--- |
| `PC03 HTTP 443` | `HTTP` | `Local Acquisition` | `Connected` (`HEALTHY`) | Thu thập API REST JSON định kỳ |
| `PC03 MQTT 1883` | `MQTT` | `Local Acquisition` | `Connected` (`HEALTHY`) | Nhận gói tin telemetry qua MQTT Broker |
| `PC03 Modbus TCP 502` | `Modbus TCP` | `Local Acquisition` | `Connected` (`HEALTHY`) | Đọc thanh ghi PLC Modbus TCP |
| `PC03 OPC UA 4840` | `OPC UA` | `Local Acquisition` | `Connected` (`HEALTHY`) | Đọc/Subscribe node từ OPC UA Server |
| `PC03 WebSocket live` | `WebSocket` | `Local Acquisition` | `Connected` (`HEALTHY`) | Nhận luồng đẩy thời gian thực `ws://` |

#### Tham số cấu hình chi tiết cho từng giao thức khi tạo/sửa Connection

| Giao thức | Tham số cấu hình cốt lõi | Ghi chú vận hành |
| :--- | :--- | :--- |
| **`HTTP`** | Base URL (`http://` / `https://`), HTTP Method (`GET`/`POST`), Path, Poll interval (`ms`), Headers / Auth (Bearer/Basic/API Key), Timeout | Phù hợp với Gateway REST, cân điện tử IP, hệ thống MES API |
| **`MQTT`** | Broker Host & Port (`1883` / `8883` TLS), Client ID, Username/Password, Topic filter (`#` hoặc topic cụ thể), QoS (`0`/`1`/`2`), JSON payload | Push-based độ trễ thấp; hỗ trợ nhiều topic trên cùng 1 broker |
| **`Modbus TCP`** | PLC IP/Host, Port (`502`), Unit/Slave ID (`1..247`), Poll interval (`ms`), Register type (`Holding`, `Input`, `Coil`, `Discrete`), Address, Register count, Byte/Word order (`Big`/`Little Endian`) | Hỗ trợ giải mã `Int16`, `UInt16`, `Int32`, `Float32`, `Float64`, `Boolean` |
| **`OPC UA`** | Endpoint URL (`opc.tcp://host:port/...`), Security Policy (`None`, `Basic256Sha256`), Security Mode, Auth (Anonymous / Username-Password), NodeId / Browse tree, Sampling interval | Duyệt trực tiếp cây địa chỉ OPC UA trong `Add Data Wizard` |
| **`WebSocket`** | WebSocket URL (`ws://` / `wss://`), Custom Headers / Token, Reconnect backoff, JSON path extraction | Dành cho luồng dữ liệu tần suất cao dạng push liên tục |

- **Xem chi tiết & Kiểm tra (`Connection Detail Drawer`):** Bấm trực tiếp vào một hàng trên bảng để mở Drawer bên phải, xem thông số kết nối, danh sách tín hiệu và chạy **`Test connection`**.

![Connection Detail Drawer & Test](images/03-data-collector/connection-drawer-test.png)

- **Menu `Actions` (`⋮`) trên từng hàng:** Cho phép **`Test connection`**, **`Add data from this`**, **`Edit`**, **`Pause…` / `Resume`**, và **`Archive`**.

![Connection Actions Menu](images/03-data-collector/connections-actions-menu.png)

### 4.2 `Add Data Wizard` (`/collector/add-data`) — 5 bước kết nối nguồn dữ liệu

1. **Bước 1 (`Target`): Chọn tài sản đích trong `Factory Model`** (ví dụ máy `AA10-01`).

![Add Data Step 1 Target](images/03-data-collector/add-data-step1-target.png)

2. **Bước 2 (`Source`): Chọn `Connection` có sẵn hoặc tạo `Connection` mới.**

![Add Data Step 2 Source](images/03-data-collector/add-data-step2-source.png)

3. **Bước 3 (`Address`): Nhập đường dẫn nguồn / topic / thanh ghi / NodeId & bấm lấy mẫu thực tế.**

![Add Data Step 3 Address](images/03-data-collector/add-data-step3-address.png)

4. **Bước 4 (`Fields`): Duyệt cây JSON mẫu (hoặc danh sách thanh ghi), tích chọn các trường cần thu thập, đặt tên `Variable`, `Unit`, `Data Type` và `Stale after`.**

![Add Data Step 4 JSON Tree](images/03-data-collector/add-data-step4-json-tree.png)

![Add Data Step 4 Field Table](images/03-data-collector/add-data-step4-field-table.png)

5. **Bước 5 (`Review`): Kiểm tra lại tóm tắt tài sản đích, nguồn kết nối và bảng tín hiệu trước khi nhấn lưu.**

![Add Data Step 5 Review](images/03-data-collector/add-data-step5-review.png)

### 4.3 `Signals` (`/collector/signals`) — Danh mục 336 Signals, `Signal Inspector` & Bulk Edit

![Signals Catalog 1440px](images/03-data-collector/signals-catalog-1440.png)

- **Cột trái (`Hierarchy`):** Cây lọc theo Site / Area / Zone / Line / Machine với nút `Expand`, `Collapse`, và `All (336)`.
- **Bộ lọc phía trên bảng:** Tìm theo tên biến, lọc theo **TYPE** (`All`, `Number`, `Integer`, `Boolean`, `String`) và **QUALITY** (`All`, `Good`, `Uncertain`, `Bad`, `Stale`, `No data`, `Paused`).
- **`Signal Inspector` (Drawer bên phải):** Bấm vào một tín hiệu để xem giá trị live cỡ lớn, `Last read`, `Last change`, lý do chất lượng, vị trí tài sản (`Location`), nguồn kết nối & địa chỉ (`Source`), cấu hình kiểu/đơn vị/`Stale after`, cùng 3 nút: **`Open in Historian`**, **`Edit`**, **`Disable`** / **`Delete`**.

![Signal Inspector](images/03-data-collector/signal-inspector.png)

![Signal Edit Dialog](images/03-data-collector/signal-edit-dialog.png)

- **Chỉnh sửa hàng loạt (`Bulk Actions`):** Tích chọn nhiều tín hiệu trên bảng để mở thanh **Bulk Bar**, hỗ trợ **`Bulk Edit Properties`** (đổi hàng loạt `Unit`, `Stale after`, `Description`) hoặc **`Bulk Edit Address`** (cập nhật nhanh địa chỉ thanh ghi/topic).

![Signals Bulk Bar](images/03-data-collector/signals-bulk-bar.png)

![Signals Bulk Properties Dialog](images/03-data-collector/signals-bulk-properties.png)

---

## Chương 5 — Navigation 4: `Data Models` (`/models`)

`Data Models` biến các tín hiệu rời rạc từ nhiều nguồn OT khác nhau thành **JSON payload có cấu trúc sạch và nhất quán** theo từng chu kỳ lấy mẫu (ví dụ `every 1 s`). Trên hệ thống tham chiếu có **36 Data Models** đang chạy (`6` máy × `6` nhóm model: `Condition`, `Energy`, `Order`, `Order progress`, `Process`, `State`).

### 5.1 Catalog Data Models, Bộ lọc & Thao tác hàng loạt

![Data Models Catalog](images/04-data-models/models-catalog.png)

- **Thanh công cụ:** Tìm theo tên/mô tả/máy, lọc theo máy (`All machines`), lọc theo trạng thái (`All states`), bộ đếm tổng (`36 models · 36 running`), nút **`+ Create model`**, và chế độ **`Select`** (chọn nhiều model để **`Pause`**, **`Resume`**, **`Duplicate to machines…`**, hoặc **`Delete…`** hàng loạt).
- **Cấu trúc thẻ Model:** Tên model, trạng thái (`Running` / `Paused`), chu kỳ (`every 1 s`), số trường (`30 fields`), chip máy (`AA10-01`), bản xem trước JSON live và menu `⋮` (`Edit`, `Duplicate…`, `Duplicate to machines…`, `Pause/Resume`, `Delete…`).

### 5.2 `Model View` (`Live body`, `Recent snapshots`, `Fields`, `Targets`)

![Model View Live Body](images/04-data-models/model-view-live-body.png)

- **`Live body`:** JSON sinh ra trực tiếp theo thời gian thực (`live`), có nút chuyển `Pretty` / `Compact`, `Copy`, tải xuống `.json`, và nhãn `Sampled ... ago`.
- **`Recent snapshots`:** Danh sách 20 bản chụp gần nhất kèm dấu thời gian; bấm vào từng dòng để đối chiếu nội dung JSON tại thời điểm đó.
- **`Fields` & `Targets`:** Bảng chi tiết từng khóa trong JSON, nguồn ánh xạ hoặc công thức Rule, cùng trạng thái chuyển tiếp sang Historian/Storage.

### 5.3 `Model Wizard` (3 bước) & `BodyTable`

1. **Bước 1 (`1 Basics`):** Nhập tên Model, mô tả và chu kỳ lấy mẫu (`Sample interval`).

![Model Wizard Step 1](images/04-data-models/model-wizard-step1.png)

2. **Bước 2 (`2 Body`):**
   - **Cột trái (`Signals`):** Cây tín hiệu theo `Factory Model`; bấm chọn để ánh xạ nhanh hoặc kéo thả sang bảng bên phải.
   - **Cột phải (`Body fields`):** Hỗ trợ thêm **`Field`** (ánh xạ tín hiệu), **`Rule`** (trường tính toán), **`Object`**, **`Array`**, **`Paste JSON`** (tự động dựng khung JSON từ mẫu có sẵn), **`Undo`** (`Ctrl+Z`), và cột **`VALUE (live)`** kiểm tra kết quả trực tiếp.

![Model Wizard Step 2 Body](images/04-data-models/model-wizard-step2-body.png)

3. **Bước 3 (`3 Review & Save`):** Kiểm tra hợp lệ (`Validate`) và nhấn **`Save & run`** (hoặc **`Save paused`**).

### 5.4 Ngôn ngữ `Rule Editor` (Đầy đủ 53 hàm tính toán & bộ lọc trạng thái)

![Model Rule Editor](images/04-data-models/model-rule-editor.png)

`Rule Editor` sử dụng trình phân tích AST an toàn (không dùng `eval`), hỗ trợ gõ `$` để tự động gợi ý theo cây tài sản:
- **Cú pháp tham chiếu dữ liệu:**
  - Tín hiệu: `$<type>[<name>].<signal_key>` (ví dụ `$machine[AA10-01].speed_1` hoặc `$line[L1].machine[M1].status`).
  - Thuộc tính tài sản: `$<type>[<name>].@name`, `.@code`, `.@type`.
- **Giới hạn an toàn:** Độ dài biểu thức tối đa `4000` ký tự (mỗi tham chiếu `$` chỉ tính 1 ký tự), tối đa `2000` tham chiếu, độ sâu AST `64`.

#### Bảng tham chiếu đầy đủ 53 hàm tích hợp (5 nhóm)

| Nhóm | Số hàm | Danh sách hàm & Cú pháp | Công dụng |
| :--- | :---: | :--- | :--- |
| **Math** | 24 | `abs(x)`, `floor(x)`, `ceil(x)`, `sqrt(x)`, `exp(x)`, `log(x, base=e)`, `log10(x)`, `log2(x)`, `sin(x)`, `cos(x)`, `tan(x)`, `asin(x)`, `acos(x)`, `atan(x)`, `atan2(y, x)`, `degrees(x)`, `radians(x)`, `sign(x)`, `round(x, digits=0)`, `pow(x, y)`, `hypot(x, y, ...)`, `min(a, b, ...)`, `max(a, b, ...)`, `clamp(x, lo, hi)` | Tính toán đại số, lượng giác, làm tròn, giới hạn biên `[lo, hi]` |
| **Filter (Stateful)** | 9 | `debounce(x, ms)`, `hold(x, ms)`, `avg(x, n)`, `ema(x, alpha)`, `delta(x)`, `rate(x)`, `hysteresis(x, low, high)`, `changed(x)`, `count_changes(x)` | Khử nhiễu, trung bình trượt `n` mẫu, làm mượt EMA, độ biến thiên `delta`/`rate`, đếm số lần đổi trạng thái |
| **String & Cast** | 11 | `str(x)`, `int(x)`, `float(x)`, `bool(x)`, `upper(s)`, `lower(s)`, `concat(a, b, ...)`, `len(s)`, `substr(s, start, length)`, `replace(s, old, new)`, `format(x, digits)` | Ép kiểu, xử lý chuỗi, ghép chuỗi và định dạng số cố định dấu thập phân |
| **Time & Quality** | 6 | `now()`, `ts($ref)`, `latest_ts($ref, ...)`, `age($ref)`, `quality($ref)`, `value_at($ref, time)` | Lấy giờ hệ thống, timestamp nguồn mới nhất (`source_timestamp`), độ trễ `age`, chất lượng `GOOD`/`UNCERTAIN`/`BAD`, truy xuất giá trị quá khứ `value_at` |
| **Logic** | 3 | `if(cond, a, b)`, `coalesce(a, b, ...)`, `isnull(x)` | Rẽ nhánh điều kiện (chỉ tính nhánh được chọn), lấy giá trị khác `null` đầu tiên, kiểm tra `null` |

### 5.5 Nhân bản hàng loạt (`Duplicate` & `Duplicate to machines`)

Khi dây chuyền có nhiều máy giống nhau (`AA10-01`..`AA10-06`), bấm menu `⋮` trên model mẫu → chọn **`Duplicate to machines…`** → tích chọn các máy đích: FactoriX tự động đổi toàn bộ tham chiếu tín hiệu sang đúng máy tương ứng.

![Model Duplicate Dialog](images/04-data-models/model-duplicate-dialog.png)

---

## Chương 6 — Navigation 5: `Historian & Storage`

### 6.1 Kiến trúc lưu trữ kép: TDengine vs PostgreSQL

```mermaid
flowchart LR
  ENG["Normalizer & Data Model Engine"]
  subgraph TD["TDengine (Time-Series Store)"]
    DB["Database: factorix_telemetry_main\n(KEEP 30d/30d/30d)"]
    ST["7 User Supertables\n(Columns + Tags Schema)"]
    SUB["324 User Subtables\n(318 Active + 6 Paused)"]
    DB --> ST --> SUB
  end
  subgraph PG["PostgreSQL (Metadata & Config)"]
    CFG["Resources, Connections, Signals,\nModels, Dashboards, Replication"]
    RO["PostgreSQL Explorer (Read-Only)\nSET TRANSACTION READ ONLY + factorix_explorer_ro"]
    CFG --> RO
  end
  ENG -->|"Ghi chuỗi thời gian tốc độ cao"| TD
  ENG -->|"Lưu metadata & cấu hình"| PG
```

### 6.2 `Storage Management` — Chế độ `TDengine` (`/historian/storage`)

![Storage Management TDengine Table](images/05-historian-storage/storage-tdengine-table.png)

- **5 Thẻ KPI phía trên:** `DATABASES` (`1`), `SUPERTABLES` (`13` tổng cả hệ thống, gồm `7` user supertables), `SUBTABLES` (`697` tổng, gồm `324` user subtables), `RECORDING` (`318` đang ghi · `6 paused`), `DRAFTS` (`0`).
- **Bộ chuyển đổi góc trên phải:** `TDengine` ↔ `PostgreSQL (read-only)`, `Refresh`, và `+ Create ▾` (`Create subtable`, `Bulk create subtables`, `Create supertable`, `Create database`).

#### Danh mục 7 User Supertables trên hệ thống tham chiếu

| Supertable (`physical_name`) | Tên hiển thị (`display_name`) | Subtables Active | Subtables Paused | Ý nghĩa nghiệp vụ |
| :--- | :--- | :---: | :---: | :--- |
| `st_energy_value` | `Energy Field Changes` | `78` | `0` | Lưu biến động các thông số điện năng (Power, Energy, Voltage, Current, THD) |
| `st_machine_condition_value` | `Machine Condition Field Changes` | `126` | `0` | Lưu biến động nhiệt độ, áp suất, rung động, độ ẩm, độ ồn |
| `st_machine_other_value` | `Machine Speed, Uptime & Environment Changes` | `42` | `0` | Lưu tốc độ, uptime và các chỉ số vận hành phụ trợ |
| `st_machine_process_change` | `Machine Process Field Changes` | `12` | `0` | Lưu thông số quy trình gia công/lắp ráp |
| `st_machine_state_change` | `Machine State Field Changes` | `24` | `0` | Lưu thay đổi `employee`, `mode`, `status`, `stop_error` |
| `st_production_order_change` | `Production Order Field Changes` | `36` | `0` | Lưu thay đổi `SO`, `WO`, `Item`, `Order Qty`, `Program`, `Cycle Time` |
| `st_production_order_progress` | `Production Order Completion Events` | `0` | `6` | Ghi sự kiện hoàn thành lệnh (`progress_line_aa10_01..06`, trạng thái **`on new event · paused`** có chủ đích) |

- **Hai chế độ xem:**
  1. **`Objects table`:** Xem phân cấp `Database > Supertable > Subtable`, chế độ ghi (`on change · recording`, `periodic · recording`, `on new event · paused`), số `Bindings`, trạng thái (`Active` / `Paused` / `Retired`) và nút `Actions ▾` (`Manage…` lifecycle).
  2. **`Topology`:** Đồ thị cấu trúc kết nối Database → Supertable → Subtable, hỗ trợ nút **`Hide system tables` / `Show system tables`** để ẩn bảng hệ thống (`signal_boolean`, v.v.) và nút **`Lineage`** để bật đường nối tới nguồn.

![Storage Management Topology](images/05-historian-storage/storage-tdengine-topology.png)

- **`Storage Object Drawer`, `Detail Page` (`Overview`, `Columns & Tags`, `Bindings`, `DDL`) & Wizards:**

![Storage Object Drawer](images/05-historian-storage/storage-object-drawer.png)

![Storage Object Detail](images/05-historian-storage/storage-object-detail.png)

![Storage Object DDL](images/05-historian-storage/storage-object-ddl.png)

![Create Subtable Wizard](images/05-historian-storage/storage-create-subtable.png)

![Bulk Create Subtables Wizard](images/05-historian-storage/storage-bulk-subtables.png)

### 6.3 `Storage Management` — Chế độ `PostgreSQL (read-only)`

Bấm nút **`PostgreSQL (read-only)`** để duyệt metadata PostgreSQL an toàn tuyệt đối:
- Mọi truy vấn chạy trong `SET TRANSACTION READ ONLY` dưới role `factorix_explorer_ro`; các bảng nhạy cảm (`secret_store`, `admin_accounts`, `sessions`, ...) bị ẩn hoàn toàn ở cả danh sách bảng lẫn đồ thị quan hệ, và các cột nhạy cảm trong `Data preview` bị che (`••••••••`).
- **3 Tab:** **`Relationships`** (khóa ngoại thực `pg_constraint` & suy luận `*_id`), **`Columns & keys`** (hiển thị `PK`, `FK`, `Reference` và `Indexes`), và **`Data preview`** (20 dòng/trang kèm nút **`Count exactly`**).

![PostgreSQL Explorer Relationships](images/05-historian-storage/pg-explorer-relationships.png)

![PostgreSQL Explorer Columns and Keys](images/05-historian-storage/pg-explorer-columns-keys.png)

![PostgreSQL Explorer Data Preview](images/05-historian-storage/pg-explorer-data-preview.png)

### 6.4 `Historian` (`/historian/historian`) — 3 Mode, `Series Picker` & 4 Tab phân tích

![Historian Trend & Statistics](images/05-historian-storage/historian-trend-and-stats.png)

- **3 Chế độ dữ liệu:**
  1. **`Raw readings`**: Toàn bộ bản ghi thô do collector thu thập (lưu theo chính sách raw retention).
  2. **`Recorded`**: Dữ liệu đã được ghi có cấu trúc vào các Subtable TDengine (`on change` / `periodic` / `on new event`).
  3. **`Reconstructed`**: Dữ liệu tái tạo từ luồng nhân bản Edge → Center.
- **`Series Picker` (Cột trái):** Cho phép chọn tối đa **8 chuỗi dữ liệu** (`0/8 selected`) từ các tab `All`, `Signals`, `Model fields`, hoặc `Recorded` (hỗ trợ cả tín hiệu chưa gán tài nguyên hoặc gắn nhãn `Edge: <tên>` khi ở chế độ Center).
- **4 Tab phân tích bên phải:**
  1. **`Trend`:** Biểu đồ đa trục theo đơn vị, kéo chuột để zoom, chế độ **`Compare`** so sánh với khoảng thời gian trước, bấm vào điểm dữ liệu để mở **`Point Inspector`**, và bảng **`Statistics of this window`** bên dưới (`Last`, `Min`, `Max`, `Average`, `Readings / Rows`, `Good %`, `Gaps`, `Coverage %`).

![Historian Point Inspector](images/05-historian-storage/historian-point-inspector.png)

  2. **`Records (buckets)`:** Bảng số liệu thô hoặc bucket tổng hợp có lọc theo series/chất lượng (`25/50/100/250` dòng/trang).

![Historian Records Tab](images/05-historian-storage/historian-records-tab.png)

  3. **`Events`:** Dòng sự kiện chuyển trạng thái chất lượng & khoảng trống dữ liệu kèm nút **`Show`** nhảy tới đúng thời điểm trên đồ thị.

![Historian Events Tab](images/05-historian-storage/historian-events-tab.png)

  4. **`Exports`:** Tạo job xuất dữ liệu `CSV` hoặc `JSON` đầy đủ từng bản ghi gốc (lưu giữ 7 ngày) kèm bảng `Recent exports` có nút `Download` / `Run again`.

![Historian Exports Tab](images/05-historian-storage/historian-exports-tab.png)

- **`Saved Views`:** Lưu lại bộ lọc chuỗi + khung thời gian thường dùng bằng **`Save view…`** và mở lại nhanh từ **`Views ▾`**.

![Historian Saved Views](images/05-historian-storage/historian-saved-views.png)

---

## Chương 7 — Navigation 6: `Dashboard` (`/dashboards`) — Hướng dẫn Chuyên sâu

`Dashboard` là trung tâm trực quan hóa vận hành của FactoriX, hỗ trợ hai kiến trúc:
- **Schema v1 (12-column Responsive Grid):** Bố cục lưới 12 cột tự co giãn với **49 loại widget** (chia làm 8 nhóm).
- **Schema v2 (Process Mimic Canvas):** Bảng vẽ tọa độ tự do (`1600×960` px) cho sơ đồ công nghệ P&ID với **61 biểu tượng công nghiệp SVG động** (chia làm 11 nhóm), đường ống kết nối dòng chảy (`Connectors`) và widget nhúng trực tiếp.

### 7.1 Quản lý danh sách Dashboard & Chế độ xem (`Dashboard View` / `Kiosk`)

![Dashboards Catalog](images/06-dashboards/dashboards-catalog.png)

- **Trang Catalog (`/dashboards`):**
  - Tìm kiếm theo tên/mô tả, chuyển tab `All dashboards` / `Archived`, nút **`Import JSON`** (nhập file dashboard `.json`) và nút **`+ New dashboard`** (chọn `12-column Grid (v1)` hoặc `Process Mimic Canvas (v2)`).
  - Mỗi thẻ Dashboard hiển thị tên, mô tả, trạng thái `Published` / `Draft`, số widget, cùng menu `⋮`: **`Open`**, **`Edit in Studio`**, **`Duplicate`**, **`Export JSON`**, **`Archive`** (trong tab Archived có thêm **`Restore`** và **`Delete permanently`**).
- **Thanh điều khiển trong Chế độ xem (`/dashboards/:id`):**
  - **Template Variables** (ví dụ `$machine`): Chuyển đổi nhanh máy (`AA10-01`..`AA10-06`) để toàn bộ widget phụ thuộc tự động đổi nguồn dữ liệu theo máy đó (được đồng bộ trên URL `?var-machine=<uuid>`).
  - **Time Range Picker**: `Last 15m`, `Last 1h`, `Last 6h`, `Last 24h`, `Last 7d`, hoặc `Custom`.
  - **Refresh Select & `Live` Indicator**: Bật `Live` (cập nhật thời gian thực qua WebSocket) hoặc chọn chu kỳ làm mới (`5s`, `10s`, `30s`, `1m`).
  - **Nút `Kiosk`**: Bật chế độ hiển thị toàn màn hình tối giản cho màn hình TV/Andon tại xưởng (ẩn Sidebar & Topbar).
  - **Menu `⋮` trên từng Widget:** **`Ad Hoc Trend`** (mở đồ thị xu hướng nhanh), **`View data`** (xem bảng số liệu thô của widget), **`View full screen`** (phóng to riêng widget).

---

### 7.2 Giải thích chi tiết TẤT CẢ 9 Live Dashboards hiện có (85 Widgets + 13 Canvas Objects)

Hệ thống hiện có **9 Dashboard đã xuất bản (Published)** với tổng cộng **85 widgets** và **13 đối tượng Canvas v2**:

#### 1. `Energy Monitoring` (9 widgets · Schema v1 · Variable: `machine`)

- **Mục đích vận hành:** Theo dõi thông số điện năng của một máy đang chọn qua biến `$machine` (`power`, `energy_1`, `energy_2`, `frequency`, `Voltage 1..4`, `Current 1..4`, `harmonic`) và đối chiếu tiêu thụ `Energy 1` giữa cả 6 máy.

![Energy Monitoring Top](images/06-dashboards/dash-01-energy-monitoring-top.png)

![Energy Monitoring Bottom](images/06-dashboards/dash-01-energy-monitoring-bottom.png)

| Widget ID | Tiêu đề | Loại | Vị trí `(x,y) w×h` | Dữ liệu & Cấu hình |
| :--- | :--- | :--- | :--- | :--- |
| `w_kpi_1` | **Power** | `kpi` | `(0,0) 3×3` | `power` (`$machine`) · `latest`, `3` chữ số thập phân, bật `sparkline` |
| `w_kpi_2` | **Energy 1** | `kpi` | `(3,0) 3×3` | `energy_1` (`$machine`) · `latest`, `1` chữ số thập phân, `sparkline` |
| `w_kpi_3` | **Energy 2** | `kpi` | `(6,0) 3×3` | `energy_2` (`$machine`) · `latest`, `1` chữ số thập phân, `sparkline` |
| `w_kpi_4` | **Frequency** | `kpi` | `(9,0) 3×3` | `frequency` (`$machine`) · `latest`, `2` chữ số thập phân, `sparkline` |
| `w_timeseries_5` | **Voltages** | `timeseries` | `(0,3) 6×7` | `Voltage 1..4` (`$machine`) · `1` chữ số thập phân |
| `w_timeseries_6` | **Currents** | `timeseries` | `(6,3) 6×7` | `Current 1..4` (`$machine`) · `3` chữ số thập phân |
| `w_pie_7` | **Current share by phase** | `pie` | `(0,10) 4×6` | `Current 1..4` (`$machine`) · tỷ trọng dòng điện giữa 4 pha |
| `w_gauge_8` | **Harmonic** | `gauge` | `(4,10) 4×6` | `harmonic` (`$machine`) · thang đo `0..10`, `2` chữ số thập phân |
| `w_bar_9` | **Energy 1 by machine** | `bar` | `(8,10) 4×6` | `energy_1` của 6 máy `AA10-01..06` · cột ngang (`horizontal`) |

#### 2. `Line Overview` (10 widgets · Schema v1)

- **Mục đích vận hành:** Tổng quan trực tiếp toàn bộ 6 máy lắp ráp `AA10-01`..`AA10-06` trong một màn hình: trạng thái, tốc độ, công suất, nhiệt độ, thời gian chu kỳ và lịch sử mã trạng thái.

![Line Overview Top](images/06-dashboards/dash-02-line-overview-top.png)

![Line Overview Bottom](images/06-dashboards/dash-02-line-overview-bottom.png)

| Widget ID | Tiêu đề | Loại | Vị trí `(x,y) w×h` | Dữ liệu & Cấu hình |
| :--- | :--- | :--- | :--- | :--- |
| `w_equipment_1` | **AA10-01** | `equipment` | `(0,0) 4×5` | `Speed 1`, `Power`, `Machine temp 1`, `Cycle time` (`AA10-01`) |
| `w_equipment_2` | **AA10-02** | `equipment` | `(4,0) 4×5` | `Speed 1`, `Power`, `Machine temp 1`, `Cycle time` (`AA10-02`) |
| `w_equipment_3` | **AA10-03** | `equipment` | `(8,0) 4×5` | `Speed 1`, `Power`, `Machine temp 1`, `Cycle time` (`AA10-03`) |
| `w_equipment_4` | **AA10-04** | `equipment` | `(0,5) 4×5` | `Speed 1`, `Power`, `Machine temp 1`, `Cycle time` (`AA10-04`) |
| `w_equipment_5` | **AA10-05** | `equipment` | `(4,5) 4×5` | `Speed 1`, `Power`, `Machine temp 1`, `Cycle time` (`AA10-05`) |
| `w_equipment_6` | **AA10-06** | `equipment` | `(8,5) 4×5` | `Speed 1`, `Power`, `Machine temp 1`, `Cycle time` (`AA10-06`) |
| `w_bar_7` | **Speed 1 by machine** | `bar` | `(0,10) 6×6` | `speed_1` của `AA10-01..06` · cột dọc (`vertical`), `1` thập phân |
| `w_bar_8` | **Power by machine** | `bar` | `(6,10) 6×6` | `power` của `AA10-01..06` · cột dọc (`vertical`), `3` thập phân |
| `w_timeseries_9` | **Speed 1 trend** | `timeseries` | `(0,16) 12×7` | Đường xu hướng `speed_1` của cả 6 máy theo thời gian |
| `w_state_timeline_10` | **Status code over time** | `state_timeline` | `(0,23) 12×6` | Dải màu lịch sử chuyển đổi `status` của cả 6 máy |

#### 3. `Machine Condition` (10 widgets · Schema v1 · Variable: `machine`)

- **Mục đích vận hành:** Chẩn đoán sức khỏe môi trường & cơ khí của máy được chọn (`$machine`): nhiệt độ môi trường, độ ẩm, độ ồn, mức dầu/nước làm mát, 7 kênh nhiệt độ, 7 kênh áp suất và 6 cảm biến rung động.

![Machine Condition Top](images/06-dashboards/dash-03-machine-condition-top.png)

![Machine Condition Bottom](images/06-dashboards/dash-03-machine-condition-bottom.png)

| Widget ID | Tiêu đề | Loại | Vị trí `(x,y) w×h` | Dữ liệu & Cấu hình |
| :--- | :--- | :--- | :--- | :--- |
| `w_kpi_1` | **Ambient temperature** | `kpi` | `(0,0) 3×3` | `ambient_temp` (`$machine`) · `1` thập phân, `sparkline` |
| `w_kpi_2` | **Humidity** | `kpi` | `(3,0) 3×3` | `humidity` (`$machine`) · `1` thập phân, `sparkline` |
| `w_kpi_3` | **Noise** | `kpi` | `(6,0) 3×3` | `noise` (`$machine`) · `1` thập phân, `sparkline` |
| `w_kpi_4` | **Liquid level** | `kpi` | `(9,0) 3×3` | `liquid_level` (`$machine`) · `1` thập phân, `sparkline` |
| `w_timeseries_5` | **Machine temperatures** | `timeseries` | `(0,3) 8×7` | `Temp 1..7` (`$machine`) · `2` thập phân |
| `w_gauge_6` | **Machine temp 7** | `gauge` | `(8,3) 4×7` | `machine_temp_7` (`$machine`) · thang đo `0..80`, `1` thập phân |
| `w_timeseries_7` | **Pressures** | `timeseries` | `(0,10) 8×7` | `Pressure 1..7` (`$machine`) · `1` thập phân |
| `w_latest_table_8` | **Current pressures** | `latest_table` | `(8,10) 4×7` | Bảng giá trị mới nhất & chất lượng của `Pressure 1..7` |
| `w_bar_9` | **Vibration by sensor** | `bar` | `(0,17) 6×6` | `Vibration 1..6` (`$machine`) · cột dọc, `3` thập phân |
| `w_histogram_10` | **Vibration 1 distribution** | `histogram` | `(6,17) 6×6` | Phân bố tần suất rung động `vibration_1` · `3` thập phân |

#### 4. `Multi-Asset & Comparative Telemetry` (11 widgets · Schema v1)

- **Mục đích vận hành:** So sánh đa tài sản nâng cao (tương quan đồng bộ đa pane `Click A / Shift+Click B`, ma trận tài sản, thống kê tổng hợp, bảng Pivot theo giờ, Pareto điện năng, Radar và Waterfall).

![Multi-Asset Top](images/06-dashboards/dash-04-multi-asset-top.png)

![Multi-Asset Bottom](images/06-dashboards/dash-04-multi-asset-bottom.png)

| Widget ID | Tiêu đề | Loại | Vị trí `(x,y) w×h` | Dữ liệu & Cấu hình |
| :--- | :--- | :--- | :--- | :--- |
| `w_p2_ts` | **Multi-Pane Synchronized Trends (Click A / Shift+Click B)** | `timeseries` | `(0,0) 12×6` | `AA10-01 Speed (rpm)`, `AA10-02 Speed (rpm)`, `AA10-01 Temp (°C)` · đồng bộ con trỏ đo chênh lệch A↔B |
| `w_p2_bar` | **Grouped Fleet Speed Comparison** | `bar` | `(0,6) 6×4` | `AA10-01..04 speed_1 (rpm)` · cột dọc |
| `w_p2_pie` | **Energy Share Across Lines** | `pie` | `(6,6) 6×4` | `AA10-01..03 energy_1` · tỷ trọng năng lượng |
| `w_p2_acmp` | **Multi-Asset Telemetry Matrix** | `asset_comparison` | `(0,10) 6×5` | So sánh `speed_1 (rpm)` & `power` của `AA10-01..03` theo cột |
| `w_p2_sum` | **Statistical Summary Table** | `summary_table` | `(6,10) 6×5` | Thống kê `min/max/avg/stddev/count/delta` của `speed_1`, `machine_temp_1`, `pressure_1` |
| `w_p2_lt` | **Latest Plant Snapshot** | `latest_table` | `(0,15) 6×5` | `pressure_1`, `liquid_level`, `ambient_temp`, `humidity` của `AA10-01` |
| `w_p2_ht` | **Raw Historian Records** | `history_table` | `(6,15) 6×5` | Bản ghi lịch sử của `AA10-01 speed_1` & `machine_temp_1` |
| `w_p2_piv` | **Hourly Telemetry Pivot Table** | `pivot_table` | `(0,20) 6×5` | Pivot `power` của `AA10-01..03` theo giờ |
| `w_p2_par` | **Pareto Energy Consumers** | `pareto` | `(6,20) 6×5` | Xếp hạng Pareto `energy_1` của `AA10-01..04` |
| `w_p2_rad` | **AA10-01 Operating Profile Radar** | `radar` | `(0,25) 6×5` | Hồ sơ 4 trục của `AA10-01`: `speed_1`, `power`, `machine_temp_1`, `humidity` |
| `w_p2_wf` | **Current Phase Load Bridge** | `waterfall` | `(6,25) 6×5` | Thác nước dòng điện 4 pha `AA10-01 current_1..4` |

#### 5. `Operations Overview (KPI & Live)` (14 widgets · Schema v1)

- **Mục đích vận hành:** Màn hình điều hành tác nghiệp trực tiếp với đầy đủ các widget đọc giá trị tức thời (`kpi`, `gauge`, `progress`, `status`, `bullet`, `range_indicator`, `value_grid`, `status_history`, `sparkline_matrix`, `collection`) và điều hướng nội bộ.

![Operations Overview Top](images/06-dashboards/dash-05-operations-overview-top.png)

![Operations Overview Bottom](images/06-dashboards/dash-05-operations-overview-bottom.png)

| Widget ID | Tiêu đề | Loại | Vị trí `(x,y) w×h` | Dữ liệu & Cấu hình |
| :--- | :--- | :--- | :--- | :--- |
| `w_p1_txt` | **Profile 1 · Operations Overview** | `text` | `(0,0) 8×2` | Khối giới thiệu Markdown |
| `w_p1_lnk` | **Quick Nav** | `link` | `(8,0) 4×2` | Nút liên kết điều hướng nhanh |
| `w_p1_div` | **Section Divider** | `divider` | `(0,2) 12×1` | Đường phân cách ngang (`horizontal`) |
| `w_p1_kpi` | **AA10-01 Line Speed** | `kpi` | `(0,3) 3×3` | `AA10-01 Speed (rpm)` · `1` thập phân, `sparkline` |
| `w_p1_gauge` | **Tank Liquid Level** | `gauge` | `(3,3) 3×4` | `Level (%)` · thang `0..100`, mục tiêu `75` |
| `w_p1_prog` | **Cycle Output Progress** | `progress` | `(6,3) 3×3` | `Output Qty` · thanh tiến độ từ `0` |
| `w_p1_stat` | **Machine Run Status** | `status` | `(9,3) 3×3` | `Status` · chỉ thị trạng thái chạy/dừng |
| `w_p1_bul` | **AA10-01 Power Bullet** | `bullet` | `(0,7) 6×2` | `Power (kW)` · thước ngang `0..5` |
| `w_p1_rng` | **Machine Temperature Envelope** | `range_indicator` | `(6,7) 6×2` | `Temp 1 (°C)` · mục tiêu `40` |
| `w_p1_vg` | **Fleet Live Telemetry Grid** | `value_grid` | `(0,9) 6×4` | Lưới 6 ô tốc độ `speed_1 (rpm)` của `AA10-01..06` |
| `w_p1_dlist` | **Published Profiles Directory** | `dashboard_list` | `(6,9) 6×4` | Danh mục liên kết các dashboard đã xuất bản |
| `w_p1_sh` | **Fleet Mode Status Matrix** | `status_history` | `(0,13) 6×4` | Ma trận lịch sử `status` của `AA10-01..03` |
| `w_p1_sm` | **Fleet Speed Sparklines** | `sparkline_matrix` | `(6,13) 6×4` | Bảng `speed_1 (rpm)` kèm sparkline của `AA10-01..03` |
| `w_p1_col` | **Repeated Machine Asset Collection** | `collection` | `(0,17) 12×5` | Bộ thẻ lặp lại `speed_1` & `power` cho `AA10-01..03` |

#### 6. `Plant Process Mimic (Canvas v2)` (Schema v2: 13 Canvas Objects + 2 Embedded Widgets)

- **Mục đích vận hành:** Sơ đồ công nghệ P&ID tương tác trên canvas tọa độ `1600×960`, kết hợp biểu tượng thiết bị động, đường ống dòng chảy và 2 widget nhúng.

![Plant Process Mimic Canvas v2](images/06-dashboards/dash-06-plant-process-mimic.png)

| Object / Widget ID | Loại (`kind`) | Tên hiển thị (`label`/`title`) | Gắn dữ liệu & Tương tác |
| :--- | :--- | :--- | :--- |
| `obj_hdr` | `label` | **Header Banner** | Tiêu đề `AA10 PROCESS MIMIC - LIVE TELEMETRY & DYNAMIC FLOW SCHEMATIC` |
| `sym_tank_1` | `symbol` | **V-101 Feed Tank** | `level`: `Tank Level (%)` (`0..100`, `bottom_up`) · Click mở `trend` |
| `sym_pump_1` | `symbol` | **P-101 Main Pump** | `state`: `Pump Speed (rpm)` · Click mở `trend` |
| `sym_valve_1` | `symbol` | **FCV-101 Control Valve** | `Load (kW)` · Click mở `trend` |
| `sym_hx_1` | `symbol` | **E-101 Cooler** | `Cooler Temp (°C)` · Click mở `trend` |
| `sym_tx_p` | `symbol` | **PT-101** | `Pressure (kPa)` · Click mở `trend` |
| `sym_tx_t` | `symbol` | **TT-101** | `Ambient (°C)` · Click mở `trend` |
| `sym_lamp_1` | `symbol` | **SYS-101 Lamp** | `Status` · Click mở `trend` |
| `conn_1`, `conn_2`, `conn_3` | `connector` | **Flow conn_1..3** | Đường ống dòng chảy gắn `AA10-01 speed_1 (rpm)` |
| `wobj_ts` (`w_p5_ts`) | `widget` (`timeseries`) | **AA10-01 Process Loop Trend** | Đồ thị xu hướng `Liquid Level (%)` & `Process Temp (°C)` nhúng trên canvas |
| `wobj_kpi` (`w_p5_kpi`) | `widget` (`kpi`) | **Supply Pressure** | `Pressure (kPa)` (`latest`, `sparkline`) nhúng trên canvas |

#### 7. `Production Orders & Progress` (5 widgets · Schema v1)

- **Mục đích vận hành:** Theo dõi lệnh sản xuất, mã sản phẩm (`item`), số lượng đặt (`order_qty`), chương trình chạy (`program`), thời gian chu kỳ (`cycle_time`) và mã trạng thái trên 6 máy.

![Production Orders & Progress](images/06-dashboards/dash-07-production-orders.png)

| Widget ID | Tiêu đề | Loại | Vị trí `(x,y) w×h` | Dữ liệu & Cấu hình |
| :--- | :--- | :--- | :--- | :--- |
| `w_latest_table_1` | **Current items and order quantities** | `latest_table` | `(0,0) 8×10` | `item` & `order_qty` của cả 6 máy `AA10-01..06` (`0` thập phân) |
| `w_latest_table_2` | **Programs running** | `latest_table` | `(8,0) 4×10` | Chương trình hiện hành trên `AA10-01..06` |
| `w_bar_3` | **Cycle time by machine** | `bar` | `(0,10) 6×6` | So sánh `cycle_time` giữa 6 máy (`vertical`, `0` thập phân) |
| `w_bar_4` | **Order quantity by machine** | `bar` | `(6,10) 6×6` | So sánh `order_qty` giữa 6 máy (`vertical`, `0` thập phân) |
| `w_status_tl` | **Status code over time** | `state_timeline` | `(0,16) 12×6` | Dòng thời gian `status` của cả 6 máy |

#### 8. `Spatial, Topology & Schedule Intelligence` (14 widgets · Schema v1)

- **Mục đích vận hành:** Trực quan hóa phân bố không gian xưởng, bản đồ nhiệt ma trận & lịch ngày, cây tỷ trọng Treemap, dòng chảy Sankey, đồ thị topology, biểu đồ cực Wind Rose, bản đồ tọa độ offline và lịch hoạt động Gantt.

![Spatial Topology Top](images/06-dashboards/dash-08-spatial-topology-top.png)

![Spatial Topology Bottom](images/06-dashboards/dash-08-spatial-topology-bottom.png)

| Widget ID | Tiêu đề | Loại | Vị trí `(x,y) w×h` | Dữ liệu & Cấu hình |
| :--- | :--- | :--- | :--- | :--- |
| `w_p4_hm` | **Machine Temperature Thermal Matrix** | `heatmap_matrix` | `(0,0) 6×4` | `AA10-01..03 machine_temp_1` |
| `w_p4_hd` | **Speed Time Distribution** | `heatmap_distribution` | `(6,0) 6×4` | `AA10-01 speed_1 (rpm)` |
| `w_p4_cal` | **Daily Energy Calendar Heatmap** | `calendar_heatmap` | `(0,4) 6×4` | `AA10-01 energy_1` |
| `w_p4_tree` | **Fleet Load Allocation Treemap** | `treemap` | `(6,4) 6×4` | `AA10-01..04 power` |
| `w_p4_ng` | **Asset Telemetry Topology** | `node_graph` | `(0,8) 6×5` | `AA10-01 speed_1`, `AA10-01 power`, `AA10-02 speed_1` |
| `w_p4_sk` | **Power Distribution Sankey Flow** | `sankey` | `(6,8) 6×5` | `AA10-01..03 power` (`horizontal`) |
| `w_p4_sp` | **Zone Thermal Overlay** | `spatial_heatmap` | `(0,13) 4×4` | `AA10-01 machine_temp_1..4` |
| `w_p4_wr` | **Harmonic / Phase Polar Distribution** | `wind_rose` | `(4,13) 4×4` | `AA10-01 frequency` & `harmonic` |
| `w_p4_geo` | **Offline Factory Coordinates Map** | `geomap` | `(8,13) 4×4` | `AA10-01..03 ambient_temp` |
| `w_p4_gnt` | **Machine Activity Interval Gantt** | `gantt` | `(0,17) 6×4` | `AA10-01 status` & `AA10-02 status` |
| `w_p4_st` | **Fleet State Timeline** | `state_timeline` | `(6,17) 6×4` | `AA10-01 mode` & `AA10-02 mode` |
| `w_p4_ev` | **Quality & Gap Audit Event Log** | `event_log` | `(0,21) 6×4` | `AA10-01 speed_1 (rpm)` & `status` |
| `w_p4_eq` | **AA10-01 Asset Card** | `equipment` | `(6,21) 3×4` | `AA10-01 status`, `speed_1`, `power` |
| `w_p4_img` | **Factory Zone Badge** | `image` | `(9,21) 3×4` | Hình ảnh nhận diện khu vực (data URL nội bộ) |

#### 9. `Statistical Quality & Process Analytics` (10 widgets · Schema v1)

- **Mục đích vận hành:** Phân tích năng lực quy trình công nghiệp (`SPC Shewhart`, `Cp/Cpk`), thống kê phân bố (`Histogram`, `Boxplot`), độ lệch chuẩn đối chiếu (`Deviation`), vùng vận hành an toàn (`Operating Envelope`), quỹ đạo đa biến (`Scatter`, `Parallel`), phổ tần số rung động (`FFT`) và biến động nến (`OHLC`).

![Statistical Quality Top](images/06-dashboards/dash-09-statistical-quality-top.png)

![Statistical Quality Bottom](images/06-dashboards/dash-09-statistical-quality-bottom.png)

| Widget ID | Tiêu đề | Loại | Vị trí `(x,y) w×h` | Dữ liệu & Cấu hình |
| :--- | :--- | :--- | :--- | :--- |
| `w_p3_hist` | **Speed Distribution Histogram** | `histogram` | `(0,0) 4×4` | `AA10-01 speed_1 (rpm)` |
| `w_p3_box` | **Multi-Machine Speed Boxplot** | `boxplot` | `(4,0) 4×4` | `AA10-01..03 speed_1 (rpm)` (`vertical`) |
| `w_p3_cap` | **Process Capability (Cp / Cpk)** | `capability_distribution` | `(8,0) 4×4` | `AA10-01 machine_temp_1` |
| `w_p3_spc` | **SPC Shewhart Control Chart** | `spc` | `(0,4) 6×5` | `AA10-01 machine_temp_1` (`individuals_mr`) |
| `w_p3_dev` | **Speed Deviation AA10-01 vs AA10-02** | `deviation_chart` | `(6,4) 6×5` | `AA10-01 speed_1` vs `AA10-02 speed_1` (`absolute`) |
| `w_p3_env` | **Pressure vs Temperature Operating Envelope** | `operating_envelope` | `(0,9) 6×5` | `AA10-01 machine_temp_1` vs `pressure_1` |
| `w_p3_scat` | **Speed vs Power XY Trajectory (EX-08)** | `scatter` | `(6,9) 6×5` | `AA10-01 speed_1` vs `power` |
| `w_p3_pll` | **Multivariate State Trajectory** | `parallel` | `(0,14) 6×5` | `speed_1`, `machine_temp_1`, `pressure_1`, `power` (`AA10-01`) |
| `w_p3_fft` | **Vibration Frequency Spectrum (FFT)** | `frequency_spectrum` | `(6,14) 6×5` | `AA10-01 vibration_1` |
| `w_p3_ohlc` | **Pressure Volatility (OHLC)** | `ohlc` | `(0,19) 12×4` | `AA10-01 pressure_1` |

---

### 7.3 Hướng dẫn `Dashboard Studio` (`/edit`) — Grid v1 & Canvas v2

```mermaid
flowchart LR
  D["Tạo mới / Mở Draft"] --> E["Thêm Widget hoặc Symbol + Gán Bindings"]
  E --> P["Cấu hình Options & Dynamic Property Bindings"]
  P --> V["Bấm Validate (Kiểm tra lỗi)"]
  V --> S["Bấm Save (Lưu bản nháp)"]
  S --> PUB["Bấm Publish (Xuất bản Revision N)"]
  PUB --> VIEW["Người dùng xem tại View / Kiosk"]
```

#### A. Thiết kế Grid v1 Studio (Click-by-Click)

1. Vào **`Dashboard`** → **`+ New dashboard`** → nhập tên, chọn **`12-column Grid (v1)`** → **`Create`**.
2. **Thêm & sắp xếp Widget:** Kéo widget từ **Widget Palette** (cột trái) thả vào lưới 12 cột. Kéo góc dưới phải để đổi kích thước, kéo thanh tiêu đề để di chuyển.

![Grid v1 Studio Palette & Inspector](images/06-dashboards/studio-v1-palette-inspector.png)

3. **Cấu hình tại `Inspector` (cột phải) qua 3 tab:**
   - **`Data`**: Chọn nguồn (`Signal`, `Data Model field`, hoặc biến `$machine`), đặt `Label`, `Unit`, `Scale`/`Offset`, `Aggregate` (`latest`, `avg`, `min`, `max`, `sum`).
   - **`Options`**: Đặt tiêu đề, căn lề, số thập phân (`decimals`), `sparkline`, ngưỡng màu (`Thresholds`), thang đo `min/max`, hướng biểu đồ.
   - **`Properties`**: Tạo **Dynamic Property Bindings** (tự động đổi màu nền, màu viền hoặc nội dung chữ khi giá trị vượt ngưỡng).

![Grid v1 Studio KPI Binding](images/06-dashboards/studio-v1-kpi-binding.png)

4. **Thanh công cụ Studio:** `Undo`/`Redo`, `12-column grid` zoom/preview, **`Variables`** (`$machine`), **`Theme`** (`Light`/`Dark`/preset), **`Validate`**, **`Save`**, **`Publish`**, và **`More ▾`** (`Preview`, `Revisions`, `Export JSON`).

#### B. Thiết kế Canvas v2 Process Mimic Studio (Click-by-Click)

1. Tạo hoặc mở Dashboard chọn **`Process Mimic Canvas (v2)`**.
2. **Điều khiển Canvas (`1600×960`):** Nút `Zoom` (`- / Fit / 100% / +`), bật/tắt lưới (`Grid`) và bắt dính (`Snap`).
3. **Thêm đối tượng từ `Symbol Palette` (cột trái):** Chọn trong **61 Industrial SVG Symbols**, hoặc thêm **`Label`**, **`Connector`** (nối dòng chảy giữa 2 thiết bị), **`Embed Widget`** (nhúng chart/KPI vào trong sơ đồ).

![Canvas v2 Studio Symbols](images/06-dashboards/studio-v2-canvas-symbols.png)

4. **Cấu hình trong `CanvasObjectInspector` (cột phải):** Chỉnh `X/Y/W/H`, góc xoay, thứ tự lớp (`Bring Forward` / `Send Backward`), khóa vị trí (`Lock`), `Fill direction` (`bottom_up`, `left_right`), **`Bindings`** gắn tín hiệu thật để tạo hiệu ứng quay/đổi màu, và **`Action`** khi click (`trend`, điều hướng sang trang/dashboard khác).

![Canvas v2 Object Inspector](images/06-dashboards/studio-v2-object-inspector.png)

---

### 7.4 Từ điển đầy đủ 49 Loại Widget (8 nhóm)

| Nhóm | Mã `type` | Tên hiển thị | Mô tả chức năng chính |
| :--- | :--- | :--- | :--- |
| **Value (6)** | `kpi` | Value | Hiển thị 1 giá trị nổi bật kèm sparkline, so sánh và ngưỡng màu |
| | `gauge` | Gauge | Đồng hồ đo dạng tròn, bán nguyệt hoặc thanh ngang |
| | `progress` | Progress | Thanh tiến độ giá trị thực tế so với mục tiêu cố định hoặc tín hiệu |
| | `bullet` | Bullet indicator | Thước Bullet hiển thị giá trị thực, vạch mục tiêu và dải định tính |
| | `range_indicator` | Range & deviation | Giá trị hiện tại đặt trong dải vận hành cho phép và điểm mục tiêu |
| | `value_grid` | Value grid | Lưới thẻ số liệu gọn nhẹ cho nhiều nguồn không đồng nhất |
| **Status (1)** | `status` | Status | Đèn/nhãn trạng thái ánh xạ giá trị sang nhãn chữ và màu sắc |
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

---

### 7.5 Thư viện đầy đủ 61 Industrial SVG Symbols (11 nhóm)

| Nhóm (11) | Số lượng | Danh sách Symbol ID |
| :--- | :---: | :--- |
| **Vessels** | 8 | `vessel_vertical`, `vessel_horizontal`, `tank_rectangular`, `silo`, `hopper`, `reactor`, `mixing_tank`, `boiler` |
| **Rotating** | 8 | `motor`, `pump_centrifugal`, `pump_pd`, `compressor`, `fan`, `blower`, `turbine`, `agitator` |
| **Valves** | 6 | `valve_gate`, `valve_ball`, `valve_butterfly`, `valve_control`, `valve_check`, `valve_solenoid` |
| **Piping** | 5 | `pipe_straight`, `pipe_elbow`, `pipe_tee`, `pipe_reducer`, `flow_arrow` |
| **Instruments** | 6 | `sensor_generic`, `transmitter`, `meter_pressure`, `meter_temperature`, `meter_flow`, `meter_level` |
| **Electrical** | 7 | `transformer`, `circuit_breaker`, `switch_disconnector`, `generator`, `busbar`, `vfd_inverter`, `battery_bank` |
| **Material Handling** | 4 | `conveyor_belt`, `roller_conveyor`, `elevator_hoist`, `agv_unit` |
| **Manufacturing** | 4 | `machine_enclosure`, `robot_arm`, `press_unit`, `workstation` |
| **Thermal** | 5 | `heat_exchanger`, `furnace_oven`, `cooling_tower`, `filter_unit`, `separator_unit` |
| **Safety & Utility** | 4 | `status_lamp`, `warning_marker`, `ventilation_unit`, `utility_door` |
| **Shapes** | 4 | `shape_rect`, `shape_ellipse`, `shape_diamond`, `shape_label_box` |

---

## Chương 8 — Navigation 7: `Edge` & Chế độ `Center` (Multi-Node Enterprise)

Navigation **`Edge`** kết nối các node **`Edge`** tại từng nhà máy với máy chủ tập trung **`Center`**, tự động thay đổi giao diện theo vai trò triển khai của node.

### 8.1 Luồng ghép nối & đồng bộ Edge ↔ Center (TLS Pinning & Dual ACK)

```mermaid
sequenceDiagram
  participant Admin as Quản trị viên
  participant Center as FactoriX Center
  participant Edge as FactoriX Edge

  Admin->>Center: Bấm "Generate Center pairing code"
  Center-->>Admin: Trả về Pairing Token + TLS SHA-256 Fingerprint
  Admin->>Edge: Nhập Center URL + Pairing Token tại /edge/connection
  Edge->>Center: Gửi yêu cầu ghép nối + Edge Cert Fingerprint
  Center->>Center: Ghim chứng chỉ Edge (TOFU / Pinning) & cấp mTLS Trust
  Center-->>Edge: Xác nhận Paired (Sync Policies mặc định)
  loop Store-and-Forward liên tục
    Edge->>Edge: Ghi sự kiện vào Replication Outbox
    Edge->>Center: Đẩy batch Catalog + History + Latest
    Center->>Center: Lưu Replication Inbox & xác thực Epoch
    Center-->>Edge: Dual ACK (Checkpoint cập nhật)
  end
```

---

### 8.2 Giao diện `Edge` trên thiết bị Edge (`Center Connection`, `Synchronization`, `Sync Health`)

#### 1. `Center Connection` (`/edge/connection`)

![Edge Center Connection](images/07-edge-center/edge-center-connection.png)

- Hiển thị tên workspace (`My Workspace`), `Installation ID`, dấu vân tay chứng chỉ TLS (`SHA-256 certificate fingerprint`), và trạng thái (`Standalone (Unpaired)` hoặc `Paired`).
- **Hướng dẫn ghép nối Edge vào Center (Click-by-Click):**
  1. Trên **Center**, vào **Edge → Edge Instances**, bấm **`Generate Center pairing code`** (hoặc **`+ Add Edge`**) để lấy **Center URL** và **Pairing Token**.
  2. Trên **Edge**, vào **Edge → Center Connection**, dán **Center URL** và **Pairing Token**, đối chiếu dấu vân tay TLS rồi nhấn **Pair with Center**.

#### 2. `Synchronization` (`/edge/sync`)

Trang quản lý đồng bộ gồm **3 tab**:
- **Tab `Policies`:** Bật/tắt và đặt chu kỳ đồng bộ cho từng luồng (`Catalog`, `Latest values`, `Historical telemetry`, `Models`, `Dashboards`).

![Edge Sync Policies](images/07-edge-center/edge-sync-policies.png)

- **Tab `Progress`:** Giám sát **Stream Queues** (hàng đợi Store-and-Forward khi mất mạng) và **Contiguous Replication Checkpoints** (mốc sequence đã được Center Dual ACK).

![Edge Sync Progress](images/07-edge-center/edge-sync-progress.png)

- **Tab `Backfill`:** Gửi yêu cầu **Request Historical Backfill** (đồng bộ bù dữ liệu lịch sử trong một khoảng thời gian quá khứ) và theo dõi danh sách **Backfill Jobs**.

![Edge Sync Backfill](images/07-edge-center/edge-sync-backfill.png)

#### 3. `Sync Health` (`/edge/diagnostics`)

![Edge Sync Health](images/07-edge-center/edge-sync-health.png)

- **3 Thẻ tổng quan:** `NODE ROLE` (`EDGE`), `TLS IDENTITY` (chứng chỉ định danh), `REPLICATION STATUS` (tỷ lệ luồng đang trực tuyến).
- **`Active Link & Security Findings`:** Cảnh báo sai lệch chứng chỉ TLS, lệch giờ hệ thống hoặc đứt kết nối.
- **`Replication Gaps` & `Quarantined Records`:** Theo dõi các khoảng hở sequence cần bù và bản ghi bị cách ly để xử lý/khôi phục.

---

### 8.3 Giao diện `Center` trên máy chủ trung tâm (`Edge Instances`, `Edge Detail`, Mounted Read-Only, Cross-Edge)

#### 1. `Edge Instances` (`/edge/instances`)

![Center Edge Instances](images/07-edge-center/center-edge-instances.png)

- **4 Thẻ lọc:** `TOTAL PAIRED`, `ONLINE`, `OFFLINE`, `REVOKED`.
- **Nút hành động:** **`Generate Center pairing code`** và **`+ Add Edge`**.
- **Bảng danh sách Edge:** Tên Edge (`Plant A Edge`, `Plant B Edge`), vị trí mount trong cây tài sản (`MOUNT`), địa chỉ endpoint, trạng thái kết nối (`ONLINE`/`OFFLINE`), sức khỏe (`HEALTHY`), phiên bản đồng bộ (`UP_TO_DATE · R1`), và `LAST SEEN`.

#### 2. `Edge Detail` (`/edge/instances/:edgeId`) — 5 Nút tác vụ & 5 Tabs quản trị

- **5 Nút tác vụ:** `Refresh`, `Test Connection`, `Pause`, `Rotate Key`, `Revoke`.
- **5 Tabs:** **`Overview`** (`Identity & TLS Trust` + `Runtime & Catalog Summary`), **`Resources`**, **`Data`**, **`Dashboards`**, **`Storage`**.

![Center Edge Detail Overview](images/07-edge-center/center-edge-detail-overview.png)

#### 3. Mounted Read-Only Catalog & Cross-Edge Dashboards / Historian

- Khi mount một Edge vào cây `Factory Model` của Center, toàn bộ **Resources**, **Connections** và **Signals** của Edge đó hiện kèm nhãn **`Read-only Edge · <Tên Edge>`** (không cho sửa/xóa định nghĩa OT từ Center).

![Center Mounted Read-Only Signals](images/07-edge-center/center-mounted-signals-readonly.png)

- Người dùng trên Center có thể kết hợp tín hiệu từ nhiều Edge (`Plant A Edge`, `Plant B Edge`) trên cùng một **Cross-Edge Dashboard** hoặc phân tích chung trong **Historian**:

![Center Cross-Edge Dashboard](images/07-edge-center/center-cross-edge-dashboard.png)

![Center Cross-Edge Historian](images/07-edge-center/center-cross-edge-historian.png)

---

## Chương 9 — Các phân hệ `Coming soon`

Nhóm **`Coming soon`** ở cuối Sidebar giới thiệu 4 phân hệ đang hoàn thiện cho các phiên bản thương mại tiếp theo:

| Phân hệ | Route | Chức năng dự kiến |
| :--- | :--- | :--- |
| **`Alarms & Events`** | `/future/alarms` | Quy tắc cảnh báo ngưỡng động, xác nhận cảnh báo (`Acknowledge`), phân cấp mức độ nghiêm trọng và thông báo đa kênh |
| **`Analytics`** | `/future/analytics` | Phân tích tương quan nâng cao, phát hiện bất thường (Anomaly Detection) và bảo trì dự đoán |
| **`Reports`** | `/future/reports` | Lập lịch xuất báo cáo sản xuất/năng lượng tự động theo ca, ngày, tuần (`PDF` / `Excel`) |
| **`Administration`** | `/future/admin` | Quản trị đa người dùng (RBAC), phân quyền chi tiết theo Site/Line, quản lý API Keys |

---

## Chương 10 — Quy trình vận hành chuẩn, Xử lý sự cố, Phím tắt & Bảng thuật ngữ

### 10.1 Bốn Quy trình vận hành chuẩn (End-to-End Playbooks)

1. **Playbook 1 — Đưa một máy mới vào giám sát hoàn chỉnh (10 phút):**
   - Tạo node `Machine` tại **Factory Model → Hierarchy Structure** → chạy **Data Collector → Add Data** (5 bước) gán tín hiệu vào máy → kiểm tra **`Good`** tại **Signals** → dùng **`Duplicate to machines…`** trên **Data Models** → chạy **`Bulk create subtables`** trong **Storage Management** → mở **Dashboard** (`Line Overview`, `Energy Monitoring`, `Machine Condition`) để xác nhận dữ liệu live.
2. **Playbook 2 — Điều tra sự cố tăng đột biến / dừng máy trong `Historian`:**
   - Mở **Historian** → chọn máy và tối đa `8` tín hiệu liên quan (`speed_1`, `machine_temp_1`, `pressure_1`, `status`) → chọn khung thời gian sự cố (`1h` / `6h` / `Custom`) → kéo chuột zoom vào điểm bất thường → bấm vào điểm dữ liệu để mở **`Point Inspector`** (đọc `Source time` & `Quality`) → chuyển tab **`Events`** để xem chuyển đổi trạng thái → xuất `CSV` ở tab **`Exports`** nếu cần gửi báo cáo.
3. **Playbook 3 — Xây dựng & Xuất bản Dashboard theo biến `$machine`:**
   - Tạo mới Dashboard (`12-column Grid v1`) → thêm Variable `machine` (loại `machine`) → kéo các widget (`kpi`, `timeseries`, `gauge`, `bar`) và gắn nguồn bằng biến `$machine` → cấu hình ngưỡng cảnh báo & Dynamic Property Bindings → bấm **`Validate`** → **`Save`** → **`Publish`** → mở chế độ **`Kiosk`** để chiếu lên màn hình xưởng.
4. **Playbook 4 — Ghép nối Edge mới về máy chủ Center:**
   - Trên **Center**, mở **Edge → Edge Instances** → **`Generate Center pairing code`** → trên **Edge**, mở **Edge → Center Connection** → nhập URL + Token và đối chiếu **TLS SHA-256** → kiểm tra luồng đồng bộ tại **Edge → Synchronization** (`Progress`) và gắn mount vào cây nhà máy trên Center.

### 10.2 Bảng xử lý sự cố thường gặp (Troubleshooting)

| Triệu chứng | Nguyên nhân phổ biến | Cách kiểm tra & khắc phục |
| :--- | :--- | :--- |
| Tín hiệu báo **`Stale`** | Thiết bị OT không gửi giá trị mới vượt quá `Stale after` | Kiểm tra **`Test connection`** tại `/collector/connections`; kiểm tra PLC/Broker hoặc tăng `Stale after` trong `Signal Edit` |
| Tín hiệu báo **`Bad`** / **`No data`** | Sai địa chỉ thanh ghi/NodeId/JSON path hoặc mất kết nối nguồn | Mở `Signal Inspector` xem `Quality reason`, kiểm tra lại địa chỉ nguồn hoặc firewall tới thiết bị |
| Subtable TDengine báo **`paused`** | Subtable đang ở trạng thái `PAUSED` (ví dụ `on new event · paused`) | Vào **Storage Management → Objects table**, bấm `⋮` → `Manage…` để `Resume` khi cần kích hoạt ghi |
| Dashboard hiển thị **`No data`** | Biến `$machine` chưa chọn máy hoặc khung `Time range` quá ngắn | Chọn lại máy ở thanh Variable phía trên Dashboard hoặc đổi `Time range` sang `Last 1h` / `Last 24h` |
| Edge báo **`Offline`** trên Center | Mất kết nối mạng hoặc chứng chỉ TLS chưa tin cậy | Kiểm tra `/edge/diagnostics` (`Sync Health`); dữ liệu vẫn được lưu an toàn trong Store-and-Forward Outbox để tự đẩy bù khi có mạng |

### 10.3 Bảng phím tắt nhanh (Keyboard Shortcuts)

| Ngữ cảnh | Phím tắt | Chức năng |
| :--- | :--- | :--- |
| **Global Shell (Mọi trang)** | `Ctrl + K` / `Cmd + K` | Mở hộp thoại Tìm kiếm toàn cục (Resources, Connections, Signals, Models, Storage, Dashboards) |
| **Hierarchy Structure (Cây)** | `↑` / `↓` / `←` / `→` | Di chuyển và mở rộng/thu gọn nhánh cây tài sản |
| **Hierarchy Structure (Cây)** | `*` | Mở rộng toàn bộ các nút cùng cấp |
| **Hierarchy Structure (Cây)** | `F2` / `Insert` / `Delete` | Sửa / Thêm con / Lưu trữ tài sản đang chọn |
| **Model Wizard (Body Builder)** | `Ctrl + Z` | Hoàn tác (`Undo`) thao tác chỉnh sửa JSON body |
| **Dashboard (Multi-Pane Trend)** | `Click` / `Shift + Click` | Chọn mốc A và mốc B để đo chênh lệch trực tiếp trên đồ thị |

### 10.4 Bảng thuật ngữ (Glossary)

- **Resource (Tài nguyên):** Thực thể vật lý/logic trong `Factory Model` (`Enterprise`, `Site`, `Area`, `Zone`, `Line`, `Machine`).
- **Connection (Kết nối):** Cấu hình giao tiếp tới nguồn dữ liệu OT (`HTTP`, `MQTT`, `Modbus TCP`, `OPC UA`, `WebSocket`).
- **Signal (Tín hiệu):** Biến dữ liệu đơn lẻ gắn vào một `Resource` và có trạng thái chất lượng (`Good`, `Uncertain`, `Bad`, `Stale`, `No data`, `Paused`, `Disabled`).
- **Data Model:** Cấu trúc JSON body động tổng hợp `Signal` và `Custom Rule` theo chu kỳ lấy mẫu.
- **Supertable / Subtable (TDengine):** `Supertable` là bảng khuôn mẫu (`Columns` + `Tags`); `Subtable` là bảng con thực tế lưu chuỗi thời gian cho từng máy/biến.
- **PostgreSQL Explorer (`factorix_explorer_ro`):** Trình duyệt metadata PostgreSQL chỉ đọc (`SET TRANSACTION READ ONLY`), tự động ẩn bảng nhạy cảm và che cột bí mật.
- **Store-and-Forward & Dual ACK:** Cơ chế Edge lưu tạm sự kiện vào Outbox khi mất mạng và chỉ cập nhật Checkpoint khi Center xác nhận đã lưu an toàn.
