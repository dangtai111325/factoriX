# FactoriX IIoT Platform — Tài liệu Wiki Vận hành & Sử dụng Toàn diện

> **Phiên bản tài liệu:** Commercial Release (`FactoriX 1.0.0` / Edge & Center Multi-Node)  
> **Ngôn ngữ:** Tiếng Việt chuyên ngành IIoT (giữ nguyên tên nút, nhãn và thuật ngữ giao diện tiếng Anh để đối chiếu chính xác trên màn hình).  
> **Đối tượng sử dụng:** Kỹ sư OT/PLC, Kỹ sư tự động hóa, Quản trị hệ thống IIoT, Vận hành viên nhà máy và Quản lý sản xuất lần đầu sử dụng FactoriX.

---

## Mục lục (Table of Contents)

- [Tổng quan & Kiến trúc hệ thống](#tổng-quan--kiến-trúc-hệ-thống)
  - [Sơ đồ kiến trúc tổng thể (OT → Edge → Center)](#sơ-đồ-kiến-trúc-tổng-thể-ot--edge--center)
  - [Quy trình Quickstart 6 bước cho người mới](#quy-trình-quickstart-6-bước-cho-người-mới)
  - [Bản đồ 7 Navigation chính & 4 phân hệ Coming soon](#bản-đồ-7-navigation-chính--4-phân-hệ-coming-soon)
- [Chương 1 — Cài đặt ban đầu, Đăng nhập & Global Shell](#chương-1--cài-đặt-ban-đầu-đăng-nhập--global-shell)
  - [1.1 Initial Setup Wizard (`/setup`): Chọn vai trò Edge vs Center](#11-initial-setup-wizard-setup-chọn-vai-trò-edge-vs-center)
  - [1.2 Đăng nhập (`/login`) & Quản lý phiên](#12-đăng-nhập-login--quản-lý-phiên)
  - [1.3 Thanh công cụ trên cùng (Topbar), Tìm kiếm toàn cục (`Ctrl+K`) & Account Menu](#13-thanh-công-cụ-trên-cùng-topbar-tìm-kiếm-toàn-cục-ctrlk--account-menu)
  - [1.4 `Revert To Zero` (Khôi phục trạng thái ban đầu)](#14-revert-to-zero-khôi-phục-trạng-thái-ban-đầu)
- [Chương 2 — Navigation 1: `Overview` (`/overview`)](#chương-2--navigation-1-overview-overview)
  - [2.1 Bốn thẻ KPI tổng hợp](#21-bốn-thẻ-kpi-tổng-hợp)
  - [2.2 Panel `Data collection` & `Data quality`](#22-panel-data-collection--data-quality)
  - [2.3 Panel `Latest values` & `Recent activity`](#23-panel-latest-values--recent-activity)
  - [2.4 Khác biệt giữa `Edge` và `Center` trên `Overview`](#24-khác-biệt-giữa-edge-và-center-trên-overview)
- [Chương 3 — Navigation 2: `Factory Model`](#chương-3--navigation-2-factory-model)
  - [3.1 `Hierarchy Structure` (`/factory/structure`)](#31-hierarchy-structure-factorystructure)
  - [3.2 `Knowledge Graph` (`/factory/graph`)](#32-knowledge-graph-factorygraph)
- [Chương 4 — Navigation 3: `Data Collector`](#chương-4--navigation-3-data-collector)
  - [4.1 `Connections` (`/collector/connections`)](#41-connections-collectorconnections)
  - [4.2 `Add Data Wizard` (`/collector/add-data`) — 5 bước kết nối nguồn dữ liệu](#42-add-data-wizard-collectoradd-data--5-bước-kết-nối-nguồn-dữ-liệu)
  - [4.3 `Signals` (`/collector/signals`) — Danh mục tín hiệu & Kiểm tra trực tiếp](#43-signals-collectorsignals--danh-mục-tín-hiệu--kiểm-tra-trực-tiếp)
- [Chương 5 — Navigation 4: `Data Models` (`/models`)](#chương-5--navigation-4-data-models-models)
  - [5.1 Catalog Data Models & Bộ lọc](#51-catalog-data-models--bộ-lọc)
  - [5.2 `Model View` (`Live body`, `Recent snapshots`, `Fields`, `Targets`)](#52-model-view-live-body-recent-snapshots-fields-targets)
  - [5.3 `Model Wizard` (3 bước) & `Rule Editor`](#53-model-wizard-3-bước--rule-editor)
  - [5.4 Nhân bản hàng loạt (`Duplicate` & `Duplicate to machines`)](#54-nhân-bản-hàng-loạt-duplicate--duplicate-to-machines)
- [Chương 6 — Navigation 5: `Historian & Storage`](#chương-6--navigation-5-historian--storage)
  - [6.1 Kiến trúc lưu trữ kép: TDengine vs PostgreSQL](#61-kiến-trúc-lưu-trữ-kép-tdengine-vs-postgresql)
  - [6.2 `Storage Management` — Chế độ `TDengine` (`/historian/storage`)](#62-storage-management--chế-độ-tdengine-historianstorage)
  - [6.3 `Storage Management` — Chế độ `PostgreSQL (read-only)`](#63-storage-management--chế-độ-postgresql-read-only)
  - [6.4 `Historian` (`/historian/historian`) — Phân tích chuỗi thời gian chuyên sâu](#64-historian-historianhistorian--phân-tích-chuỗi-thời-gian-chuyên-sâu)
- [Chương 7 — Navigation 6: `Dashboard` (`/dashboards`) — Hướng dẫn Chuyên sâu](#chương-7--navigation-6-dashboard-dashboards--hướng-dẫn-chuyên-sâu)
  - [7.1 Quản lý danh sách Dashboard & Chế độ xem (`Dashboard View`)](#71-quản-lý-danh-sách-dashboard--chế-độ-xem-dashboard-view)
  - [7.2 Giải thích chi tiết TẤT CẢ 9 Live Dashboards hiện có](#72-giải-thích-chi-tiết-tất-cả-9-live-dashboards-hiện-có)
  - [7.3 Hướng dẫn `Dashboard Studio` (`/edit`) — Grid v1 & Canvas v2](#73-hướng-dẫn-dashboard-studio-edit--grid-v1--canvas-v2)
  - [7.4 Từ điển đầy đủ 49 Loại Widget (8 nhóm)](#74-từ-điển-đầy-đủ-49-loại-widget-8-nhóm)
  - [7.5 Thư viện đầy đủ 61 Industrial SVG Symbols (11 nhóm)](#75-thư-viện-đầy-đủ-61-industrial-svg-symbols-11-nhóm)
- [Chương 8 — Navigation 7: `Edge` & Chế độ `Center` (Multi-Node Enterprise)](#chương-8--navigation-7-edge--chế-độ-center-multi-node-enterprise)
  - [8.1 Luồng ghép nối & đồng bộ Edge ↔ Center (TLS Pinning & Dual ACK)](#81-luồng-ghép-nối--đồng-bộ-edge--center-tls-pinning--dual-ack)
  - [8.2 Giao diện `Edge` trên thiết bị Edge (`Center Connection`, `Synchronization`, `Sync Health`)](#82-giao-diện-edge-trên-thiết-bị-edge-center-connection-synchronization-sync-health)
  - [8.3 Giao diện `Center` trên máy chủ trung tâm (`Edge Instances`, `Edge Detail`, Mounted Read-Only, Cross-Edge)](#83-giao-diện-center-trên-máy-chủ-trung-tâm-edge-instances-edge-detail-mounted-read-only-cross-edge)
- [Chương 9 — Các phân hệ `Coming soon`](#chương-9--các-phân-hệ-coming-soon)
- [Chương 10 — Quy trình vận hành chuẩn, Xử lý sự cố & Bảng thuật ngữ](#chương-10--quy-trình-vận-hành-chuẩn-xử-lý-sự-cố--bảng-thuật-ngữ)

---

## Tổng quan & Kiến trúc hệ thống

**FactoriX IIoT Platform** là nền tảng thu thập, chuẩn hóa, mô hình hóa, lưu trữ chuỗi thời gian (time-series) và trực quan hóa dữ liệu công nghiệp hợp nhất. Hệ thống hỗ trợ hai chế độ triển khai:

1. **Edge Node (`Edge`)**: Triển khai trực tiếp tại nhà máy/xưởng. Kết nối thiết bị OT (`HTTP`, `MQTT`, `Modbus TCP`, `OPC UA`, `WebSocket`), chạy Data Models cục bộ, lưu trữ dữ liệu vào `TDengine` + `PostgreSQL`, hiển thị Dashboard thời gian thực, và có thể hoạt động độc lập hoặc ghép nối để đồng bộ lên `Center`.
2. **Center Node (`Center`)**: Triển khai tại trung tâm doanh nghiệp. Không thu thập OT trực tiếp; tiếp nhận dữ liệu nhân bản (Store-and-Forward) từ nhiều `Edge` qua kênh TLS có ghim chứng chỉ (SHA-256 pinning), mount cây tài sản/tín hiệu dưới dạng Read-Only và cho phép xây dựng `Data Models`, `Historian`, `Dashboard` liên nhà máy (Cross-Edge).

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

Nếu bạn lần đầu mở FactoriX, hãy thực hiện đúng theo trình tự 6 bước dưới đây để đi từ con số 0 đến một hệ thống giám sát hoàn chỉnh:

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
| **2** | **Factory Model** | `Hierarchy Structure` | `/factory/structure` | Quản lý cây phân cấp nhà máy (Site → Area → Line → Machine) theo chuẩn ISA-95 |
| | | `Knowledge Graph` | `/factory/graph` | Đồ thị trực quan hóa mối quan hệ giữa tài sản, kết nối, tín hiệu và bảng lưu trữ |
| **3** | **Data Collector** | `Connections` | `/collector/connections` | Quản lý kết nối OT (`HTTP`, `MQTT`, `Modbus TCP`, `OPC UA`, `WebSocket`), kiểm tra kết nối & trạng thái |
| | | *(Wizard)* `Add Data` | `/collector/add-data` | Trình hướng dẫn 5 bước để thêm kết nối/tín hiệu mới và gắn vào tài sản |
| | | `Signals` | `/collector/signals` | Danh mục toàn bộ tín hiệu (ví dụ 336 signals), lọc theo cây tài sản, kiểm tra & chỉnh sửa hàng loạt |
| **4** | **Data Models** | *(Không có con)* | `/models` | Thiết kế cấu trúc JSON body động từ tín hiệu và Rule tính toán theo chu kỳ lấy mẫu |
| **5** | **Historian & Storage** | `Storage Management` | `/historian/storage` | Quản lý vật lý `TDengine` (Database, Supertable, Subtable, Bindings, DDL) & `PostgreSQL (read-only)` Explorer |
| | | `Historian` | `/historian/historian` | Phân tích lịch sử chuỗi thời gian: `Trend`, `Compare`, `Statistics`, `Records`, `Events`, `Exports`, `Saved Views` |
| **6** | **Dashboard** | *(Không có con)* | `/dashboards` | Danh mục Dashboard, chế độ xem vận hành (`View`/`Kiosk`) và trình thiết kế `Dashboard Studio` (Grid v1 & Canvas v2) |
| **7** | **Edge** | *(Edge)* `Center Connection` / *(Center)* `Edge Instances` | `/edge/connection` / `/edge/instances` | Ghép nối Edge ↔ Center; quản lý danh sách Edge và chi tiết từng Edge trên Center |
| | | `Synchronization` | `/edge/sync` | Chính sách đồng bộ (`Policies`), tiến độ hàng đợi (`Progress`) và đồng bộ bù (`Backfill`) |
| | | `Sync Health` | `/edge/diagnostics` | Giám sát bảo mật TLS, cảnh báo kết nối, `Replication Gaps` và `Quarantined Records` |
| — | **Coming soon** | `Alarms & Events`, `Analytics`, `Reports`, `Administration` | `/future/*` | 4 phân hệ mở rộng chuẩn bị phát hành (hiển thị trang giới thiệu lộ trình) |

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
   - Nhập **Admin username** (`<username>`), **Display name** và **Password** (`<password>` — tối thiểu theo chính sách bảo mật).
   - Nhấn **`Create workspace & finish`** để hoàn tất và đăng nhập vào hệ thống.

### 1.2 Đăng nhập (`/login`) & Quản lý phiên

![Login Page](images/00-shell-auth/login-page.png)

- Truy cập địa chỉ web của FactoriX (ví dụ `http://<host>:8080/login`).
- Nhập **`Username`** (`<username>`) và **`Password`** (`<password>`), sau đó nhấn **`Sign in`**.
- Hệ thống dùng cookie phiên an toàn (`HttpOnly`). Nếu quên mật khẩu, liên hệ quản trị viên hệ thống để cấp mã đặt lại tại `/forgot-password`.

### 1.3 Thanh công cụ trên cùng (Topbar), Tìm kiếm toàn cục (`Ctrl+K`) & Account Menu

Thanh **Topbar** nằm cố định phía trên mọi màn hình và gồm các thành phần sau (từ trái sang phải):

1. **Breadcrumb ngữ cảnh**: Hiển thị vị trí hiện tại (ví dụ: `Data Collector > Connections`).
2. **Badge vai trò triển khai (`Edge` hoặc `Center`)**: Cho biết bạn đang thao tác trên node `Edge` hay `Center`.
3. **Indicator `Collector: online` (trên Edge)**: Chấm xanh nhấp nháy cho biết tiến trình thu thập OT cục bộ đang chạy bình thường.
4. **Ô tìm kiếm toàn cục (`Search resources, signals, models...` | `Ctrl K`)**:
   - Nhấn trực tiếp vào thanh tìm kiếm hoặc bấm tổ hợp phím **`Ctrl + K`** (Windows/Linux) / **`Cmd + K`** (macOS) ở bất kỳ trang nào.
   - Cho phép nhảy nhanh tới **Resources**, **Connections**, **Signals**, **Data Models**, **Storage Objects**, hoặc **Dashboards**.

![Global Search Ctrl+K](images/00-shell-auth/global-search-ctrl-k.png)

5. **Nút chuông thông báo**: Hiển thị cảnh báo hệ thống / trạng thái tác vụ nền.
6. **Account Menu (góc trên bên phải)**: Hiển thị tên hiển thị và vai trò (ví dụ `Administrator`). Nhấn vào để mở menu tài khoản hoặc đăng xuất (**`Sign out`**).

![Account Menu](images/00-shell-auth/account-menu.png)

> **Nhóm `Coming soon`**: Ở cuối Sidebar có mục **`Coming soon`** kèm nhãn `Soon`. Khi bấm vào một mục như `Alarms & Events`, màn hình xem trước giới thiệu tính năng sắp ra mắt sẽ hiện ra để người dùng nắm lộ trình mà không gây lỗi điều hướng.

![Coming Soon Preview](images/00-shell-auth/coming-soon-preview.png)

### 1.4 `Revert To Zero` (Khôi phục trạng thái ban đầu)

Ở góc dưới bên trái Sidebar có nút **`Revert To Zero`**. Đây là chức năng **nguy hiểm (destructive)** dùng trong môi trường lab/staging để xóa sạch toàn bộ dữ liệu cấu hình và đưa hệ thống về màn hình Setup ban đầu.

![Revert To Zero Modal](images/00-shell-auth/revert-to-zero-modal.png)

- Khi bấm **`Revert To Zero`**, hộp thoại xác nhận yêu cầu nhập đúng cụm từ xác nhận mới kích hoạt nút xóa.
- **Cảnh báo:** Không thực hiện thao tác này trên hệ thống đang chạy sản xuất (Production) nếu chưa sao lưu cơ sở dữ liệu.

---

## Chương 2 — Navigation 1: `Overview` (`/overview`)

Trang **`Overview`** là màn hình đầu tiên bạn thấy sau khi đăng nhập, cung cấp bức tranh tức thời về sức khỏe toàn hệ thống.

![Overview 1440px](images/01-overview/overview-1440.png)

- **Nút hành động góc trên bên phải:**
  - **`Refresh`**: Tải lại ngay toàn bộ số liệu tổng quan và trạng thái collector.
  - **`+ Add data`** *(chỉ hiện trên Edge)*: Mở nhanh trình hướng dẫn 5 bước `/collector/add-data`.

### 2.1 Bốn thẻ KPI tổng hợp

| Thẻ KPI | Ý nghĩa các con số | Liên kết điều hướng |
| :--- | :--- | :--- |
| **RESOURCES** | Tổng số tài sản trong `Factory Model` (ví dụ `16`) và số lượng máy (`6 machines`) | `View hierarchy →` (`/factory/structure`) |
| **SIGNALS** | Tỷ lệ tín hiệu đạt chất lượng `Good` trên tổng số tín hiệu (ví dụ `336 of 336 good` — `100% good quality`) | `View signals →` (`/collector/signals`) |
| **CONNECTIONS** | Số kết nối OT đang trực tuyến (ví dụ `5 online` / `5 configured`) | `Manage →` (`/collector/connections`) |
| **DATA MODELS** | Tổng số Data Models đã định nghĩa và số lượng đang chạy (`36` / `Models defined · 36 running`) | `Model catalog →` (`/models`) |

### 2.2 Panel `Data collection` & `Data quality`

1. **Panel `Data collection`** *(bên trái)*:
   - Badge trạng thái góc phải: **`Collecting normally`** (xanh lá) khi mọi kết nối đang nhận dữ liệu ổn định.
   - **4 ô chỉ số bên trong:**
     - `COLLECTORS ONLINE`: Số collector đang hoạt động (`1/1`).
     - `CONNECTIONS ONLINE`: Số kết nối OT đang kết nối (`5/5`).
     - `LAST DATA RECEIVED`: Khoảng thời gian từ lần nhận gói dữ liệu gần nhất (ví dụ `4 s ago`).
     - `INGESTION RATE`: Tốc độ nạp dữ liệu hiện tại tính theo giá trị/phút (ví dụ `16536 values/min`).
   - Nút **`View connections`** mở nhanh trang `/collector/connections`.
2. **Panel `Data quality`** *(bên phải)*:
   - Biểu đồ vòng **Donut Chart** tổng hợp phân bố chất lượng của toàn bộ tín hiệu theo màu sắc: `Good` (xanh lá), `Uncertain` (vàng), `Bad` (đỏ), `Stale` (xám đậm), `No data` (xám nhạt), `Paused`, `Disabled`.
   - Liên kết **`View signals`** mở nhanh trang `/collector/signals`.

### 2.3 Panel `Latest values` & `Recent activity`

- **`Latest values`**: Bảng hiển thị các tín hiệu vừa cập nhật gần nhất (`Signal`, `Resource`, `Value`, `Quality`, `Updated`). Nhấn `View all signals →` để xem đầy đủ.
- **`Recent activity`**: Nhật ký kiểm toán (Audit Log) các thao tác gần đây nhất trong hệ thống (tạo/sửa/xóa tài sản, kết nối, dashboard, model) kèm thời gian tương đối.

### 2.4 Khác biệt giữa `Edge` và `Center` trên `Overview`

- Trên **`Edge`**: Hiển thị `Data collection` (Collector & OT connections cục bộ) và nút `+ Add data`.
- Trên **`Center`**: Không có thu thập OT cục bộ nên ẩn nút `+ Add data` và hiển thị panel **`Edge fleet summary`** (`EDGES ONLINE`, `OFFLINE / CATCH-UP`, `MIRRORED SIGNALS`, `PENDING INBOX`) kèm liên kết `Manage Edges →`.

---

## Chương 3 — Navigation 2: `Factory Model`

`Factory Model` định nghĩa **"cái gì ở đâu"** trong nhà máy trước khi bạn gán dữ liệu cảm biến vào đó. Navigation này gồm 2 mục con: `Hierarchy Structure` và `Knowledge Graph`.

### 3.1 `Hierarchy Structure` (`/factory/structure`)

![Hierarchy Structure](images/02-factory-model/hierarchy-structure-main.png)

Giao diện chia làm 2 cột rõ ràng:

- **Cột trái — Cây phân cấp tài sản (Asset Tree):**
  - Hỗ trợ phân cấp chuẩn công nghiệp: **Enterprise / Tenant → Site** (ví dụ `DongNai`) → **Factory / Area** (`Factory-1`) → **Line / Zone** (`ASSY`) → **Work Cell / Line Unit** (`Assembly - AA10-01 (A1)`) → **Machine** (`AA10-01`..`AA10-06`).
  - Mỗi nút hiển thị icon loại tài sản, tên, mã định danh (`Code`) và chấm trạng thái dữ liệu.
  - **Phím tắt điều hướng nhanh trên cây:** `↑↓←→` để di chuyển/mở rộng, `*` để mở rộng cùng cấp, `F2` để sửa, `Ins` để thêm con, `Del` để lưu trữ (Archive).
- **Cột phải — Bảng chi tiết tài sản được chọn:**
  - **Header tài sản:** Tên tài sản, loại (`Line`, `Machine`, v.v.), `Code`, badge trạng thái (`Good`, `No signals`), cùng 3 nút thao tác: **`+ Add data`**, **`Edit`**, **`More ▾`** (`Move…`, `Archive…`).
  - **Thẻ `Details`**: Thuộc tính tùy biến (Metadata Key-Value) của tài sản.
  - **Thẻ `Sub-units` / `Signals`**: Tab chuyển đổi giữa danh sách tài sản con bên dưới hoặc danh sách tín hiệu đang gắn trực tiếp vào tài sản này (kèm nút nhảy sang `/collector/signals?resourceId=...`).
  - **Thẻ `Change history`**: Lịch sử thay đổi (Audit events) của riêng tài sản đó.

#### Hướng dẫn thao tác: Tạo & Sửa tài sản (Click-by-Click)

1. Vào **Factory Model → Hierarchy Structure**.
2. Để thêm tài sản mới:
   - Bấm nút **`+ Add`** ở thanh trên cùng (hoặc chọn tài sản cha trên cây rồi bấm **`+ Add under <tên>`**).
   - Trong hộp thoại **Add Resource**, chọn **Type** (`Site`, `Area`, `Line`, `Machine`, ...), nhập **Name** và **Code** (mã duy nhất, không dấu cách). Nhấn **Save**.

![Add Asset Modal](images/02-factory-model/hierarchy-add-asset.png)

3. Để sửa thông tin hoặc thêm thuộc tính (Metadata):
   - Chọn tài sản trên cây → bấm nút **`Edit`** ở cột phải → cập nhật tên, mô tả hoặc thêm cặp Key/Value → nhấn **Save**.

![Edit Asset Modal](images/02-factory-model/hierarchy-edit-asset.png)

4. Để di chuyển hoặc lưu trữ (Archive): Bấm **`More ▾`** → chọn **`Move…`** (đổi node cha) hoặc **`Archive…`** (đưa vào kho lưu trữ, giữ toàn vẹn lịch sử).

### 3.2 `Knowledge Graph` (`/factory/graph`)

`Knowledge Graph` trực quan hóa toàn bộ cấu trúc nhà máy dưới dạng đồ thị tương tác (Interactive Node-Edge Graph), giúp người dùng mới nhìn thấy ngay tài sản nào nối với kết nối nào và sở hữu bao nhiêu tín hiệu.

![Knowledge Graph Full](images/02-factory-model/knowledge-graph-full.png)

- **Thanh điều khiển đồ thị:**
  - **Layout / Fit View / Zoom In / Zoom Out**: Căn giữa toàn bộ đồ thị hoặc phóng to vào một nhánh nhà máy.
  - **Bộ lọc hiển thị**: Lọc theo loại node (`Site`, `Area`, `Line`, `Machine`, `Connection`, `Signal`), tìm kiếm nhanh theo tên.
- **Panel Inspector bên phải**: Khi bấm vào bất kỳ node nào trên đồ thị, panel bên phải mở ra hiển thị chi tiết thuộc tính, số lượng tín hiệu, trạng thái kết nối và nút nhảy nhanh sang `Hierarchy Structure` hoặc `Signals`.

![Knowledge Graph Inspector](images/02-factory-model/knowledge-graph-inspector.png)

---

## Chương 4 — Navigation 3: `Data Collector`

`Data Collector` là nơi bạn kết nối với thiết bị OT thực tế tại nhà máy, thu thập dữ liệu thô và biến chúng thành các **Signals** có ngữ cảnh trong `Factory Model`.

### 4.1 `Connections` (`/collector/connections`)

![Connections List](images/03-data-collector/connections-list.png)

- **5 Thẻ KPI lọc nhanh phía trên:** `TOTAL` (tổng số kết nối, ví dụ `5`), `CONNECTED` (`5`), `IDLE` (chưa gắn tín hiệu), `NEEDS ATTENTION` (lỗi/mất kết nối), `PAUSED` (đang tạm dừng).
- **Thanh tìm kiếm & Bộ lọc giao thức:** Hỗ trợ tìm theo tên/endpoint và lọc theo 5 giao thức công nghiệp:
  - **`HTTP`** (REST JSON polling)
  - **`MQTT`** (Subscribe topic JSON/payload)
  - **`Modbus TCP`** (Đọc Holding/Input Registers, Coils, Discrete Inputs)
  - **`OPC UA`** (Duyệt Node tree & subscribe/poll)
  - **`WebSocket`** (Luồng đẩy thời gian thực `ws://` / `wss://`)
- **Nút `Test all shown`:** Kiểm tra kết nối đồng loạt tới mọi endpoint đang hiển thị và gắn kết quả trực tiếp lên từng hàng.
- **Bảng kết nối (`NAME & PROTOCOL`, `ENDPOINT`, `COLLECTOR SITE`, `SIGNALS`, `LAST DATA`, `STATUS`, `ACTIONS`):**
  - Bấm vào một hàng để mở **Connection Detail Drawer** bên phải, xem chi tiết cấu hình, danh sách tín hiệu thuộc kết nối đó và chạy **`Test connection`**.

![Connection Detail Drawer & Test](images/03-data-collector/connection-drawer-test.png)

- **Menu `Actions` (`⋮`) trên từng hàng:** Cho phép `Test connection`, `Add data from this` (mở Wizard nối tiếp), `Edit`, `Pause…` / `Resume`, và `Archive`.

![Connection Actions Menu](images/03-data-collector/connections-actions-menu.png)

### 4.2 `Add Data Wizard` (`/collector/add-data`) — 5 bước kết nối nguồn dữ liệu

Đây là trình hướng dẫn từng bước giúp người mới dễ dàng đưa dữ liệu từ thiết bị OT vào FactoriX:

1. **Bước 1 (`Target`): Chọn vị trí trong `Factory Model`** — Chọn tài sản (ví dụ `AA10-01`) nơi các tín hiệu sắp tạo sẽ gắn vào.

![Add Data Step 1 Target](images/03-data-collector/add-data-step1-target.png)

2. **Bước 2 (`Source`): Chọn hoặc tạo `Connection`** — Chọn kết nối có sẵn hoặc khai báo kết nối mới (`HTTP`, `MQTT`, `Modbus TCP`, `OPC UA`, `WebSocket`).

![Add Data Step 2 Source](images/03-data-collector/add-data-step2-source.png)

3. **Bước 3 (`Address / Endpoint`): Cấu hình địa chỉ đọc dữ liệu** — Nhập đường dẫn API, MQTT topic, thanh ghi Modbus hoặc NodeId OPC UA, rồi bấm **Fetch / Test sample** để lấy mẫu dữ liệu thật từ thiết bị.

![Add Data Step 3 Address](images/03-data-collector/add-data-step3-address.png)

4. **Bước 4 (`Fields & Mapping`): Chọn trường dữ liệu từ cây JSON / danh sách thanh ghi** — FactoriX tự phân tích cấu trúc JSON mẫu thành cây để bạn tích chọn các trường cần thu thập, đặt tên biến (`Variable`), đơn vị (`Unit`), kiểu dữ liệu (`Float64`, `Int64`, `Boolean`, `String`) và ngưỡng `Stale after`.

![Add Data Step 4 JSON Tree](images/03-data-collector/add-data-step4-json-tree.png)

![Add Data Step 4 Field Table](images/03-data-collector/add-data-step4-field-table.png)

5. **Bước 5 (`Review & Commit`): Kiểm tra lại toàn bộ & Hoàn tất** — Xem tóm tắt kết nối, tài sản đích và danh sách tín hiệu sẽ tạo, sau đó nhấn **Create & Start Collecting**.

![Add Data Step 5 Review](images/03-data-collector/add-data-step5-review.png)

### 4.3 `Signals` (`/collector/signals`) — Danh mục tín hiệu & Kiểm tra trực tiếp

![Signals Catalog 1440px](images/03-data-collector/signals-catalog-1440.png)

- **Cột trái (`Hierarchy`)**: Cây tài sản thu gọn với nút `Expand`, `Collapse`, và `All (336)` để lọc tín hiệu theo Site / Area / Line / Machine.
- **Thanh lọc phía trên bảng:** Tìm theo tên biến/mô tả, lọc theo **TYPE** (`All`, `Number`, `Integer`, `Boolean`, `String`) và **QUALITY** (`All`, `Good`, `Uncertain`, `Bad`, `Stale`, `No data`, `Paused`).
- **Bảng tín hiệu:** Hiển thị `Signal Variable`, `Resource`, `Connection`, `Live Value` (tự động cập nhật real-time), `Quality Badge`, và `Last Updated`.
- **`Signal Inspector` (Drawer bên phải khi bấm vào 1 tín hiệu):**
  - Hiển thị giá trị hiện tại cỡ lớn, thời gian đọc gần nhất (`Last read`), thời gian đổi giá trị (`Last change`), lý do chất lượng (`Quality`), vị trí tài sản (`Location`), nguồn kết nối & địa chỉ (`Source`), cấu hình kiểu/đơn vị/`Stale after`, cùng các nút: **`Open in Historian`**, **`Edit`**, **`Disable`** / **`Delete`**.

![Signal Inspector](images/03-data-collector/signal-inspector.png)

![Signal Edit Dialog](images/03-data-collector/signal-edit-dialog.png)

- **Thao tác hàng loạt (Bulk Actions):** Tích chọn nhiều tín hiệu trên bảng để mở thanh **Bulk Bar** phía trên, cho phép chỉnh sửa hàng loạt thuộc tính (`Bulk Edit Properties`) hoặc địa chỉ nguồn (`Bulk Edit Address`).

![Signals Bulk Bar](images/03-data-collector/signals-bulk-bar.png)

![Signals Bulk Properties Dialog](images/03-data-collector/signals-bulk-properties.png)

---

## Chương 5 — Navigation 4: `Data Models` (`/models`)

`Data Models` cho phép bạn **thiết kế cấu trúc JSON body sạch** kết hợp dữ liệu từ nhiều máy/tín hiệu khác nhau và bổ sung trường tính toán (Calculated Rules) theo chu kỳ lấy mẫu riêng (ví dụ `every 1 s`), phục vụ lưu trữ Historian có cấu trúc hoặc gửi tới hệ thống MES/WMS/ERP.

### 5.1 Catalog Data Models & Bộ lọc

![Data Models Catalog](images/04-data-models/models-catalog.png)

- Thanh công cụ phía trên: Tìm theo tên/mô tả/máy, lọc theo máy (`All machines`), lọc theo trạng thái (`All states`), bộ đếm tổng (`36 models · 36 running`), nút **`+ Create model`**, và chế độ **`Select`** để Pause/Resume/Duplicate/Delete hàng loạt.
- Mỗi thẻ Model hiển thị: Tên model (ví dụ `AA10-01 · Condition`), trạng thái (`Running` / `Paused`), chu kỳ lấy mẫu (`every 1 s`), số trường (`30 fields`), máy liên quan (`AA10-01`), khung **JSON preview live** và menu `⋮` (`Edit`, `Duplicate…`, `Duplicate to machines…`, `Pause/Resume`, `Delete…`).

### 5.2 `Model View` (`Live body`, `Recent snapshots`, `Fields`, `Targets`)

Khi bấm vào một thẻ Model, bạn vào trang chi tiết gồm 4 phần:

![Model View Live Body](images/04-data-models/model-view-live-body.png)

1. **`Live body` (bên trái):** Hiển thị gói JSON mới nhất được sinh ra theo thời gian thực (`live`), có nút chuyển `Pretty` / `Compact`, `Copy`, tải xuống `.json`, và nhãn thời gian lấy mẫu (`Sampled ... ago`).
2. **`Recent snapshots` (bên phải):** Danh sách 20 bản chụp (snapshots) gần nhất kèm dấu thời gian; bấm vào từng dòng để xem nội dung JSON của snapshot đó.
3. **`Fields` (bên dưới):** Bảng toàn bộ các khóa (keys) trong JSON body, kiểu dữ liệu, nguồn tín hiệu hoặc biểu thức Rule tương ứng.
4. **`Targets / Delivery`:** Hiển thị trạng thái giao nhận dữ liệu sang Historian/Storage hoặc hệ thống đích.

### 5.3 `Model Wizard` (3 bước) & `Rule Editor`

Bấm **`+ Create model`** (hoặc `Edit`) để mở trình thiết kế 3 bước:

1. **Bước 1 (`1 Basics`):** Đặt tên Model, mô tả, và chọn chu kỳ lấy mẫu (`Sample interval`, ví dụ `1000 ms`).

![Model Wizard Step 1](images/04-data-models/model-wizard-step1.png)

2. **Bước 2 (`2 Body`):**
   - Cột trái: Cây tín hiệu (`Signals`) theo `Factory Model` để kéo/thả hoặc bấm chọn ánh xạ vào cấu trúc JSON.
   - Cột phải (`Body fields`): Cây thiết kế JSON hỗ trợ thêm **`Field`** (ánh xạ tín hiệu), **`Rule`** (trường tính toán), **`Object`** (object lồng nhau), **`Array`**, **`Paste JSON`** (dán mẫu JSON để tạo khung tự động), nút **`Undo`** (`Ctrl+Z`), và cột **`VALUE (live)`** xem trước giá trị ngay khi đang thiết kế.

![Model Wizard Step 2 Body](images/04-data-models/model-wizard-step2-body.png)

3. **`Rule Editor` (Trường tính toán):** Khi thêm hoặc sửa một trường `Rule`, bạn có thể viết biểu thức toán học/logic kết hợp nhiều tín hiệu đầu vào (ví dụ chuyển đổi đơn vị, tính hiệu suất, làm tròn, nối chuỗi điều kiện `if/else`) và kiểm tra kết quả ngay trên mẫu live.

![Model Rule Editor](images/04-data-models/model-rule-editor.png)

4. **Bước 3 (`3 Review & Save`):** Kiểm tra lỗi cấu trúc (`Validate`), xem bản xem trước JSON hoàn chỉnh và chọn **`Save & run`** hoặc **`Save paused`**.

### 5.4 Nhân bản hàng loạt (`Duplicate` & `Duplicate to machines`)

Trong dây chuyền có nhiều máy giống nhau (ví dụ `AA10-01` đến `AA10-06`), bạn chỉ cần thiết kế chuẩn 1 Model cho `AA10-01`, sau đó chọn **`Duplicate to machines…`** trên menu `⋮` để chọn `AA10-02`..`AA10-06`: FactoriX sẽ tự động ánh xạ lại toàn bộ tín hiệu tương ứng theo từng máy!

![Model Duplicate Dialog](images/04-data-models/model-duplicate-dialog.png)

---

## Chương 6 — Navigation 5: `Historian & Storage`

Navigation này quản lý tầng lưu trữ vật lý và phân tích dữ liệu lịch sử, gồm 2 mục con: `Storage Management` và `Historian`.

### 6.1 Kiến trúc lưu trữ kép: TDengine vs PostgreSQL

FactoriX tách bạch rõ ràng hai cơ sở dữ liệu chuyên dụng:

```mermaid
flowchart LR
  ENG["Normalizer & Data Model Engine"]
  subgraph TD["TDengine (Time-Series Store)"]
    DB["Database: factorix_telemetry_main\n(KEEP 30d/30d/30d)"]
    ST["Supertables (13)\n(Định nghĩa Schema Columns + Tags)"]
    SUB["Subtables (697)\n(Mỗi máy/biến là 1 bảng con gắn Bindings)"]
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

- **5 Thẻ KPI phía trên:** `DATABASES` (`1`), `SUPERTABLES` (`13`), `SUBTABLES` (`697`), `RECORDING` (`318` đang ghi · `6 paused`), `DRAFTS` (`0`).
- **Bộ chuyển đổi góc trên phải:** Chuyển giữa **`TDengine`** và **`PostgreSQL (read-only)`**, nút **`Refresh`**, và menu **`+ Create ▾`** (`Create subtable`, `Bulk create subtables`, `Create supertable`, `Create database`).
- **Hai chế độ xem chính:**
  1. **`Objects table` (Bảng phân cấp):** Lọc theo tên, loại (`Database`, `Supertable`, `Subtable`), trạng thái (`Active`, `Paused`, `Retired`), tùy chọn `Show system objects`, `Expand STables` / `Collapse all`.
     - **Ý nghĩa các cột:**
       - `HIERARCHY`: `Database` → `Supertable` (ví dụ `st_machine_state_change`) → `Subtable` (ví dụ `state_aa10_01_status`).
       - `SCHEMA / POLICY`: Chính sách lưu giữ (`KEEP 30d,30d,30d · us`), số cột/tags của Supertable, hoặc **chế độ ghi (Recording mode)** của Subtable:
         - `on change · recording`: Chỉ ghi khi giá trị thay đổi và đang hoạt động.
         - `periodic · recording`: Ghi định kỳ theo chu kỳ.
         - `on new event · paused`: Ghi khi có sự kiện mới nhưng đang tạm dừng (ví dụ 6 subtables `progress_line_aa10_01..06` dưới `st_production_order_progress` được cấu hình tạm dừng có chủ đích khi chưa kích hoạt sự kiện hoàn thành lệnh sản xuất).
       - `COUNT / BINDINGS`: Số bảng con hoặc số nguồn dữ liệu (`1 binding`, `4 bindings`) đang đổ vào subtable.
       - `STATUS / RECORDING`: `Active` / `Paused` / `Retired`.
  2. **`Topology` (Đồ thị cấu trúc):** Hiển thị trực quan cây Database → Supertable → Subtable, hỗ trợ nút **`Hide system tables` / `Show system tables`** để ẩn các bảng hệ thống (`signal_boolean`, v.v.) và nút **`Lineage`** để bật đường nối tới tín hiệu/model nguồn.

![Storage Management Topology](images/05-historian-storage/storage-tdengine-topology.png)

- **`Storage Object Drawer` & `Detail Page`:** Bấm vào bất kỳ đối tượng nào để mở Drawer xem nhanh hoặc bấm `Open page` để vào trang chi tiết gồm 4 tab: **`Overview`**, **`Columns & Tags`**, **`Bindings`**, và **`DDL`** (xem câu lệnh `CREATE STABLE` / `CREATE TABLE` thực tế của TDengine).

![Storage Object Drawer](images/05-historian-storage/storage-object-drawer.png)

![Storage Object Detail](images/05-historian-storage/storage-object-detail.png)

![Storage Object DDL](images/05-historian-storage/storage-object-ddl.png)

- **Wizards tạo mới (`Create subtable` & `Bulk create subtables`):** Hỗ trợ tạo 1 subtable hoặc tạo hàng loạt subtables cho nhiều máy cùng lúc từ một Supertable mẫu và gắn Bindings tự động.

![Create Subtable Wizard](images/05-historian-storage/storage-create-subtable.png)

![Bulk Create Subtables Wizard](images/05-historian-storage/storage-bulk-subtables.png)

### 6.3 `Storage Management` — Chế độ `PostgreSQL (read-only)`

Bấm nút **`PostgreSQL (read-only)`** ở góc trên bên phải của `Storage Management` để mở **PostgreSQL Explorer**:

- **Cơ chế bảo mật Read-Only nhiều lớp:** Mọi truy vấn chạy trong giao dịch `SET TRANSACTION READ ONLY` dưới role chuyên biệt `factorix_explorer_ro`; các bảng chứa thông tin nhạy cảm (`secret_store`, `admin_accounts`, `sessions`, v.v.) bị ẩn hoàn toàn ở cả danh mục bảng lẫn đồ thị quan hệ (`Relationships`), và các cột nhạy cảm trong `Data preview` được che (`••••••••`).
- **3 Tab chi tiết cho bảng được chọn:**
  1. **`Relationships`**: Liệt kê và trực quan hóa các khóa ngoại thực (`pg_constraint`) và khóa ngoại suy luận (`*_id`) giữa các bảng trong schema `public`.

![PostgreSQL Explorer Relationships](images/05-historian-storage/pg-explorer-relationships.png)

  2. **`Columns & keys`**: Hiển thị tên cột, kiểu dữ liệu, `Nullable`, badge **`PK`** (Primary Key) / **`FK`** (Foreign Key), cột **`Reference`** (bảng.cột đích) và bảng **`Indexes`** kèm danh sách cột đánh chỉ mục.

![PostgreSQL Explorer Columns and Keys](images/05-historian-storage/pg-explorer-columns-keys.png)

  3. **`Data preview`**: Xem trước 20 dòng/trang dữ liệu đã che thông tin nhạy cảm, kèm nút **`Count exactly`** để đếm chính xác tổng số dòng của bảng (timeout an toàn 10 giây).

![PostgreSQL Explorer Data Preview](images/05-historian-storage/pg-explorer-data-preview.png)

### 6.4 `Historian` (`/historian/historian`) — Phân tích chuỗi thời gian chuyên sâu

![Historian Trend & Statistics](images/05-historian-storage/historian-trend-and-stats.png)

- **Thanh điều khiển trên cùng:**
  - **Chế độ dữ liệu:** `Raw readings` (dữ liệu thô từ collector), `Recorded` (dữ liệu đã ghi theo bảng Storage), `Reconstructed` (dữ liệu tái tạo từ Edge replication).
  - **Khung thời gian (`Time range`):** Chọn nhanh `5m`, `15m`, `1h`, `6h`, `24h`, `7d`, `30d`, `Custom`, bật/tắt **`Follow live`** (trượt theo thời gian thực), và **`Refresh`**.
  - **Công cụ phía trên:** **`Views ▾`** (mở danh sách cấu hình đã lưu), **`Save view…`**, **`Copy link`** (chia sẻ URL kèm chuỗi & khung giờ), **`Export ▾`** (`CSV` / `JSON`).
- **Cột trái (`Series Picker`):** Chọn tối đa **8 chuỗi dữ liệu** (`0/8 selected`) từ tab `All`, `Signals`, `Model fields`, hoặc `Recorded`.
- **4 Tab phân tích bên phải:**
  1. **`Trend`:** Biểu đồ đa trục theo đơn vị, hỗ trợ kéo zoom trực tiếp trên biểu đồ, chế độ **`Compare`** so sánh với kỳ trước, bấm vào bất kỳ điểm dữ liệu nào để mở **`Point Inspector`** (xem giá trị, chất lượng, timestamp nguồn, nút zoom quanh điểm), và bảng **`Statistics of this window`** bên dưới (`Last`, `Min`, `Max`, `Average`, `Readings / Rows`, `Good %`, `Gaps`, `Coverage %`).

![Historian Point Inspector](images/05-historian-storage/historian-point-inspector.png)

  2. **`Records (buckets)`:** Bảng dữ liệu thô hoặc bucket tổng hợp có lọc theo series/chất lượng và phân trang (`25/50/100/250` dòng/trang).

![Historian Records Tab](images/05-historian-storage/historian-records-tab.png)

  3. **`Events`:** Dòng sự kiện thay đổi trạng thái/chất lượng (`Quality transitions`, `Gaps`) kèm nút `Show` nhảy thẳng tới thời điểm đó trên biểu đồ.

![Historian Events Tab](images/05-historian-storage/historian-events-tab.png)

  4. **`Exports`:** Tạo job xuất dữ liệu `CSV` hoặc `JSON` chứa toàn bộ bản ghi thô trong cửa sổ thời gian (không bị gộp bucket; file lưu giữ 7 ngày) kèm bảng `Recent exports` có nút `Download` / `Run again`.

![Historian Exports Tab](images/05-historian-storage/historian-exports-tab.png)

- **`Saved Views`:** Lưu lại tổ hợp chuỗi dữ liệu và khung thời gian thường dùng để mở lại chỉ với 1 cú click.

![Historian Saved Views](images/05-historian-storage/historian-saved-views.png)

---

## Chương 7 — Navigation 6: `Dashboard` (`/dashboards`) — Hướng dẫn Chuyên sâu

`Dashboard` là trung tâm trực quan hóa vận hành của FactoriX, hỗ trợ hai kiến trúc:
- **Schema v1 (12-column Responsive Grid):** Bố cục lưới 12 cột linh hoạt với **49 loại widget** phân tích, KPI, xu hướng, thống kê, bản đồ và điều hướng.
- **Schema v2 (Process Mimic Canvas):** Bảng vẽ tọa độ tự do (`1600×960` px) cho sơ đồ công nghệ P&ID với **61 biểu tượng công nghiệp SVG động**, đường ống/dòng chảy (`Connectors`) và widget nhúng trực tiếp.

### 7.1 Quản lý danh sách Dashboard & Chế độ xem (`Dashboard View`)

![Dashboards Catalog](images/06-dashboards/dashboards-catalog.png)

- **Trang Catalog (`/dashboards`):**
  - Tìm kiếm theo tên/mô tả, chuyển tab `All dashboards` / `Archived`, nút **`Import JSON`** (nhập file dashboard `.json`) và nút **`+ New dashboard`** (chọn tạo `12-column Grid (v1)` hoặc `Process Mimic Canvas (v2)`).
  - Mỗi thẻ Dashboard hiển thị tên, mô tả, trạng thái `Published` / `Draft`, số widget, cùng menu `⋮` (`Open`, `Edit in Studio`, `Duplicate`, `Export JSON`, `Archive`).
- **Thanh điều khiển trong Chế độ xem (`/dashboards/:id`):**
  - **Template Variables** (ví dụ biến `machine`): Cho phép đổi máy (`AA10-01`..`AA10-06`) để toàn bộ widget phụ thuộc tự động cập nhật theo máy đó.
  - **Time Range Picker**: Chọn nhanh cửa sổ thời gian (`Last 15m`, `Last 1h`, `Last 6h`, `Last 24h`, `Last 7d`, `Custom`).
  - **Refresh Select & `Live` Indicator**: Bật `Live` (cập nhật thời gian thực qua WebSocket) hoặc chọn chu kỳ làm mới tự động (`5s`, `10s`, `30s`, `1m`).
  - **Nút `Kiosk`**: Mở chế độ toàn màn hình tối giản cho màn hình TV/Andon tại xưởng (ẩn Sidebar & Topbar).
  - **Nút `Edit`**: Chuyển vào `Dashboard Studio`.
  - **Menu `⋮` trên từng Widget**: Hỗ trợ **`Ad Hoc Trend`** (mở đồ thị xu hướng bật lên nhanh), **`View data`** (xem bảng số liệu thô của widget), và **`View full screen`** (phóng to riêng widget đó).

---

### 7.2 Giải thích chi tiết TẤT CẢ 9 Live Dashboards hiện có

Hệ thống hiện có **9 Dashboard đã xuất bản (Published)** bao phủ toàn bộ nhu cầu giám sát năng lượng, dây chuyền, tình trạng máy, lệnh sản xuất, phân tích thống kê SPC và sơ đồ công nghệ P&ID:

#### 1. `Energy Monitoring` (9 widgets · Schema v1 · Variable: `machine`)

- **Mục đích vận hành:** Giám sát các thông số điện năng (công suất, điện năng tiêu thụ tích lũy, tần số, điện áp 3 pha, dòng điện 3 pha, sóng hài) của một máy được chọn qua biến `machine`, đồng thời so sánh mức tiêu thụ `Energy 1` giữa các máy trong dây chuyền.

![Energy Monitoring Top](images/06-dashboards/dash-01-energy-monitoring-top.png)

![Energy Monitoring Bottom](images/06-dashboards/dash-01-energy-monitoring-bottom.png)

| ID | Tiêu đề Widget | Loại (`type`) | Ý nghĩa & Cấu hình hiển thị |
| :--- | :--- | :--- | :--- |
| `w_kpi_1` | **Power** | `kpi` | Công suất tức thời (kW) của máy đang chọn ở biến `machine` |
| `w_kpi_2` | **Energy 1** | `kpi` | Điện năng tiêu thụ kênh 1 (kWh) |
| `w_kpi_3` | **Energy 2** | `kpi` | Điện năng tiêu thụ kênh 2 (kWh) |
| `w_kpi_4` | **Frequency** | `kpi` | Tần số lưới điện (Hz) |
| `w_timeseries_5` | **Voltages** | `timeseries` | Đồ thị xu hướng điện áp các pha theo thời gian |
| `w_timeseries_6` | **Currents** | `timeseries` | Đồ thị xu hướng dòng điện các pha theo thời gian |
| `w_pie_7` | **Current share by phase** | `pie` | Tỷ trọng dòng điện phân bổ giữa các pha |
| `w_gauge_8` | **Harmonic** | `gauge` | Đồng hồ đo độ méo sóng hài (THD) kèm ngưỡng cảnh báo |
| `w_bar_9` | **Energy 1 by machine** | `bar` | Biểu đồ cột so sánh `Energy 1` của cả 6 máy `AA10-01`..`AA10-06` |

#### 2. `Line Overview` (10 widgets · Schema v1)

- **Mục đích vận hành:** Bảng điều khiển tổng quan toàn bộ **6 máy lắp ráp (`AA10-01` đến `AA10-06`)** trong một màn hình: trạng thái tức thời từng máy, tốc độ, công suất và lịch sử mã trạng thái chạy/dừng.

![Line Overview Top](images/06-dashboards/dash-02-line-overview-top.png)

![Line Overview Bottom](images/06-dashboards/dash-02-line-overview-bottom.png)

| ID | Tiêu đề Widget | Loại (`type`) | Ý nghĩa & Cấu hình hiển thị |
| :--- | :--- | :--- | :--- |
| `w_equipment_1`..`6` | **AA10-01** .. **AA10-06** | `equipment` | 6 thẻ thiết bị đại diện cho 6 máy; mỗi thẻ hiển thị trạng thái máy + tối đa 6 thông số chính (`speed`, `power`, `temp`, `cycle_time`, v.v.) |
| `w_bar_7` | **Speed 1 by machine** | `bar` | So sánh tốc độ (`speed_1`) giữa 6 máy |
| `w_bar_8` | **Power by machine** | `bar` | So sánh công suất tiêu thụ giữa 6 máy |
| `w_timeseries_9` | **Speed 1 trend** | `timeseries` | Xu hướng biến động tốc độ `speed_1` của dây chuyền |
| `w_state_timeline_10` | **Status code over time** | `state_timeline` | Dải màu lịch sử chuyển đổi `status` của các máy theo thời gian |

#### 3. `Machine Condition` (10 widgets · Schema v1 · Variable: `machine`)

- **Mục đích vận hành:** Chẩn đoán sức khỏe cơ khí & môi trường của từng máy (nhiệt độ môi trường, độ ẩm, độ ồn, mức chất lỏng, nhiệt độ máy, áp suất và rung động).

![Machine Condition Top](images/06-dashboards/dash-03-machine-condition-top.png)

![Machine Condition Bottom](images/06-dashboards/dash-03-machine-condition-bottom.png)

| ID | Tiêu đề Widget | Loại (`type`) | Ý nghĩa & Cấu hình hiển thị |
| :--- | :--- | :--- | :--- |
| `w_kpi_1` | **Ambient temperature** | `kpi` | Nhiệt độ môi trường quanh máy (°C) |
| `w_kpi_2` | **Humidity** | `kpi` | Độ ẩm tương đối (%) |
| `w_kpi_3` | **Noise** | `kpi` | Độ ồn đo tại vị trí máy (dB) |
| `w_kpi_4` | **Liquid level** | `kpi` | Mức chất lỏng bôi trơn/làm mát (%) |
| `w_timeseries_5` | **Machine temperatures** | `timeseries` | Xu hướng các kênh nhiệt độ của máy |
| `w_gauge_6` | **Machine temp 7** | `gauge` | Đồng hồ đo nhiệt độ điểm trọng yếu `temp_7` |
| `w_timeseries_7` | **Pressures** | `timeseries` | Xu hướng các kênh áp suất |
| `w_latest_table_8` | **Current pressures** | `latest_table` | Bảng giá trị áp suất hiện tại & chất lượng tín hiệu |
| `w_bar_9` | **Vibration by sensor** | `bar` | So sánh biên độ rung theo từng cảm biến |
| `w_histogram_10` | **Vibration 1 distribution** | `histogram` | Phân bố tần suất rung động `vibration_1` trong cửa sổ thời gian |

#### 4. `Multi-Asset & Comparative Telemetry` (11 widgets · Schema v1)

- **Mục đích vận hành:** So sánh đa tài sản nâng cao (tương quan đồng bộ nhiều biểu đồ, ma trận so sánh đa biến, bảng tổng hợp thống kê, Pareto tiêu thụ năng lượng, Radar đa chiều và cầu Waterfall).

![Multi-Asset Top](images/06-dashboards/dash-04-multi-asset-top.png)

![Multi-Asset Bottom](images/06-dashboards/dash-04-multi-asset-bottom.png)

| ID | Tiêu đề Widget | Loại (`type`) | Ý nghĩa & Cấu hình hiển thị |
| :--- | :--- | :--- | :--- |
| `w_p2_ts` | **Multi-Pane Synchronized Trends (Click A / Shift+Click B)** | `timeseries` | Đồ thị nhiều pane đồng bộ con trỏ; hỗ trợ Click chọn mốc A và `Shift+Click` chọn mốc B để đo chênh lệch (EX-09) |
| `w_p2_bar` | **Grouped Fleet Speed Comparison** | `bar` | Biểu đồ cột nhóm so sánh tốc độ các máy |
| `w_p2_pie` | **Energy Share Across Lines** | `pie` | Tỷ trọng năng lượng giữa các dây chuyền/máy |
| `w_p2_acmp` | **Multi-Asset Telemetry Matrix** | `asset_comparison` | Ma trận so sánh nhiều máy theo từng cột chỉ tiêu |
| `w_p2_sum` | **Statistical Summary Table** | `summary_table` | Bảng thống kê `min`, `max`, `avg`, `stddev`, `count`, `delta` cho nhiều nguồn |
| `w_p2_lt` | **Latest Plant Snapshot** | `latest_table` | Ảnh chụp giá trị mới nhất toàn xưởng |
| `w_p2_ht` | **Raw Historian Records** | `history_table` | Bảng các bản ghi lịch sử thô từ Historian |
| `w_p2_piv` | **Hourly Telemetry Pivot Table** | `pivot_table` | Bảng tổng hợp Pivot theo khung giờ và nguồn |
| `w_p2_par` | **Pareto Energy Consumers** | `pareto` | Biểu đồ Pareto xếp hạng máy tiêu thụ điện cao nhất kèm đường tích lũy % |
| `w_p2_rad` | **AA10-01 Operating Profile Radar** | `radar` | Biểu đồ mạng nhện đánh giá hồ sơ vận hành đa thông số của `AA10-01` |
| `w_p2_wf` | **Current Phase Load Bridge** | `waterfall` | Biểu đồ thác nước phân rã đóng góp tải theo từng pha |

#### 5. `Operations Overview (KPI & Live)` (14 widgets · Schema v1)

- **Mục đích vận hành:** Trình diễn bộ chỉ số vận hành trực tiếp (KPI số lớn, Gauge, Progress, Bullet, Range Indicator, Value Grid, Sparklines và Dynamic Collection lặp lại theo tài sản).

![Operations Overview Top](images/06-dashboards/dash-05-operations-overview-top.png)

![Operations Overview Bottom](images/06-dashboards/dash-05-operations-overview-bottom.png)

| ID | Tiêu đề Widget | Loại (`type`) | Ý nghĩa & Cấu hình hiển thị |
| :--- | :--- | :--- | :--- |
| `w_p1_txt` | **Profile 1 · Operations Overview** | `text` | Tiêu đề & mô tả Markdown giới thiệu dashboard |
| `w_p1_lnk` | **Quick Nav** | `link` | Nút điều hướng nhanh sang trang/dashboard khác |
| `w_p1_div` | **Section Divider** | `divider` | Đường phân cách bố cục theo nhóm |
| `w_p1_kpi` | **AA10-01 Line Speed** | `kpi` | Tốc độ dây chuyền `AA10-01` |
| `w_p1_gauge` | **Tank Liquid Level** | `gauge` | Đồng hồ đo mức chất lỏng bồn chứa |
| `w_p1_prog` | **Cycle Output Progress** | `progress` | Thanh tiến độ sản lượng chu kỳ so với mục tiêu |
| `w_p1_stat` | **Machine Run Status** | `status` | Chỉ thị trạng thái chạy/dừng với ánh xạ nhãn màu |
| `w_p1_bul` | **AA10-01 Power Bullet** | `bullet` | Thước đo Bullet so sánh công suất thực tế với mục tiêu & dải ngưỡng |
| `w_p1_rng` | **Machine Temperature Envelope** | `range_indicator` | Hiển thị nhiệt độ hiện tại nằm trong hay ngoài dải vận hành chuẩn |
| `w_p1_vg` | **Fleet Live Telemetry Grid** | `value_grid` | Lưới thẻ đọc giá trị tức thời nhiều nguồn khác nhau |
| `w_p1_dlist` | **Published Profiles Directory** | `dashboard_list` | Danh mục liên kết nhanh tới các dashboard đã xuất bản |
| `w_p1_sh` | **Fleet Mode Status Matrix** | `status_history` | Ma trận lịch sử chế độ hoạt động theo bucket thời gian |
| `w_p1_sm` | **Fleet Speed Sparklines** | `sparkline_matrix` | Bảng tốc độ kèm đồ thị sparkline thu gọn cho từng máy |
| `w_p1_col` | **Repeated Machine Asset Collection** | `collection` | Tự động nhân bản mẫu thẻ hiển thị cho tập hợp máy được chọn |

#### 6. `Plant Process Mimic (Canvas v2)` (Schema v2: 13 Canvas Objects + 2 Embedded Widgets)

- **Mục đích vận hành:** Sơ đồ công nghệ P&ID tương tác trên canvas tọa độ `1600×960`, kết hợp các biểu tượng thiết bị công nghiệp SVG có hiệu ứng động (bơm quay, màu sắc theo giá trị live), đường ống kết nối dòng chảy và 2 biểu đồ/KPI nhúng trực tiếp.

![Plant Process Mimic Canvas v2](images/06-dashboards/dash-06-plant-process-mimic.png)

- **Danh sách 13 đối tượng trên Canvas (`objects`) & 2 widget nhúng (`widgets`):**
  - `obj_hdr` (`label`): Băng tiêu đề `AA10 PROCESS MIMIC - LIVE TELEMETRY & DYNAMIC FLOW SCHEMATIC`.
  - `sym_tank_1` (`symbol`): **V-101 Feed Tank** — hiển thị mức bồn chứa (`%`).
  - `sym_pump_1` (`symbol`): **P-101 Main Pump** — hiển thị tốc độ bơm (`rpm`), có animation quay khi hoạt động.
  - `sym_valve_1` (`symbol`): **FCV-101 Control Valve** — van điều khiển lưu lượng (`kW`).
  - `sym_hx_1` (`symbol`): **E-101 Cooler** — bộ trao đổi nhiệt làm mát (`°C`), đổi màu theo ngưỡng nhiệt.
  - `sym_tx_p` (`symbol`): **PT-101** — cảm biến áp suất (`kPa`).
  - `sym_tx_t` (`symbol`): **TT-101** — cảm biến nhiệt độ (`°C`).
  - `sym_lamp_1` (`symbol`): **SYS-101 Lamp** — đèn báo trạng thái hệ thống.
  - `conn_1`, `conn_2`, `conn_3` (`connector`): 3 đường ống kết nối dòng chảy giữa Bồn → Bơm → Van → Bộ làm mát.
  - `wobj_ts` (`widget` → `w_p5_ts` `timeseries`): **AA10-01 Process Loop Trend** nhúng trực tiếp phía dưới sơ đồ.
  - `wobj_kpi` (`widget` → `w_p5_kpi` `kpi`): **Supply Pressure** nhúng trực tiếp góc dưới phải.

#### 7. `Production Orders & Progress` (5 widgets · Schema v1)

- **Mục đích vận hành:** Theo dõi lệnh sản xuất (`SO` / `WO`), mã sản phẩm (`Item`), số lượng đặt hàng (`Order quantity`), chương trình chạy (`Program`) và thời gian chu kỳ (`Cycle time`) trên toàn bộ các máy.

![Production Orders & Progress](images/06-dashboards/dash-07-production-orders.png)

| ID | Tiêu đề Widget | Loại (`type`) | Ý nghĩa & Cấu hình hiển thị |
| :--- | :--- | :--- | :--- |
| `w_latest_table_1` | **Current items and order quantities** | `latest_table` | Bảng mã sản phẩm và số lượng lệnh đang chạy trên từng máy |
| `w_latest_table_2` | **Programs running** | `latest_table` | Chương trình gia công/lắp ráp hiện hành trên từng máy |
| `w_bar_3` | **Cycle time by machine** | `bar` | So sánh thời gian chu kỳ (giây) giữa các máy |
| `w_bar_4` | **Order quantity by machine** | `bar` | So sánh sản lượng lệnh đặt hàng giữa các máy |
| `w_status_tl` | **Status code over time** | `state_timeline` | Lịch sử trạng thái vận hành liên quan đến tiến độ lệnh |

#### 8. `Spatial, Topology & Schedule Intelligence` (14 widgets · Schema v1)

- **Mục đích vận hành:** Trực quan hóa dữ liệu theo không gian xưởng, bản đồ nhiệt thời gian/ma trận, cấu trúc cây/lưu lượng Sankey, đồ thị topology, biểu đồ lịch sử Gantt và nhật ký sự kiện chất lượng.

![Spatial Topology Top](images/06-dashboards/dash-08-spatial-topology-top.png)

![Spatial Topology Bottom](images/06-dashboards/dash-08-spatial-topology-bottom.png)

| ID | Tiêu đề Widget | Loại (`type`) | Ý nghĩa & Cấu hình hiển thị |
| :--- | :--- | :--- | :--- |
| `w_p4_hm` | **Machine Temperature Thermal Matrix** | `heatmap_matrix` | Ma trận nhiệt độ 2D giữa các máy và biến nhiệt độ |
| `w_p4_hd` | **Speed Time Distribution** | `heatmap_distribution` | Phân bố tốc độ tiến hóa theo trục thời gian |
| `w_p4_cal` | **Daily Energy Calendar Heatmap** | `calendar_heatmap` | Bản đồ nhiệt tiêu thụ năng lượng theo từng ngày/giờ |
| `w_p4_tree` | **Fleet Load Allocation Treemap** | `treemap` | Biểu đồ ô phân bổ tỷ trọng tải trên toàn đội máy |
| `w_p4_ng` | **Asset Telemetry Topology** | `node_graph` | Đồ thị topology có hướng giữa các nút tài sản & tín hiệu |
| `w_p4_sk` | **Power Distribution Sankey Flow** | `sankey` | Sơ đồ dòng chảy năng lượng Sankey từ nguồn tới từng tải |
| `w_p4_sp` | **Zone Thermal Overlay** | `spatial_heatmap` | Lớp phủ nhiệt độ tại các tọa độ mặt bằng khu vực |
| `w_p4_wr` | **Harmonic / Phase Polar Distribution** | `wind_rose` | Biểu đồ hoa gió cực (Polar) phân tích pha/sóng hài |
| `w_p4_geo` | **Offline Factory Coordinates Map** | `geomap` | Bản đồ tọa độ nhà máy nội bộ (chạy 100% offline không cần Internet) |
| `w_p4_gnt` | **Machine Activity Interval Gantt** | `gantt` | Biểu đồ Gantt thể hiện khoảng thời gian chạy/dừng/bảo trì |
| `w_p4_st` | **Fleet State Timeline** | `state_timeline` | Dòng thời gian trạng thái toàn đội máy |
| `w_p4_ev` | **Quality & Gap Audit Event Log** | `event_log` | Nhật ký sự kiện chuyển trạng thái chất lượng và khoảng trống dữ liệu |
| `w_p4_eq` | **AA10-01 Asset Card** | `equipment` | Thẻ tổng hợp thông số máy `AA10-01` |
| `w_p4_img` | **Factory Zone Badge** | `image` | Hình ảnh/nhãn nhận diện khu vực nhà máy (nhúng cục bộ dạng data URL) |

#### 9. `Statistical Quality & Process Analytics` (10 widgets · Schema v1)

- **Mục đích vận hành:** Phân tích năng lực quy trình (SPC Shewhart, `Cp`/`Cpk`), biểu đồ hộp (Boxplot), độ lệch giữa hai máy, vùng vận hành an toàn (`Operating Envelope`), quỹ đạo XY, phổ tần số rung động `FFT` và biểu đồ nến biến động áp suất `OHLC`.

![Statistical Quality Top](images/06-dashboards/dash-09-statistical-quality-top.png)

![Statistical Quality Bottom](images/06-dashboards/dash-09-statistical-quality-bottom.png)

| ID | Tiêu đề Widget | Loại (`type`) | Ý nghĩa & Cấu hình hiển thị |
| :--- | :--- | :--- | :--- |
| `w_p3_hist` | **Speed Distribution Histogram** | `histogram` | Biểu đồ tần suất phân bố tốc độ |
| `w_p3_box` | **Multi-Machine Speed Boxplot** | `boxplot` | Biểu đồ hộp (trung vị, tứ phân vị, ngoại lai) so sánh tốc độ nhiều máy |
| `w_p3_cap` | **Process Capability (Cp / Cpk)** | `capability_distribution` | Phân bố mẫu thực tế kèm giới hạn USL/LSL và chỉ số `Cp`, `Cpk` |
| `w_p3_spc` | **SPC Shewhart Control Chart** | `spc` | Biểu đồ kiểm soát thống kê quá trình với đường `UCL` / `CL` / `LCL` |
| `w_p3_dev` | **Speed Deviation AA10-01 vs AA10-02** | `deviation_chart` | Độ lệch tốc độ (giá trị thực hoặc %) giữa `AA10-01` và máy tham chiếu `AA10-02` |
| `w_p3_env` | **Pressure vs Temperature Operating Envelope** | `operating_envelope` | Điểm vận hành 2D (Áp suất vs Nhiệt độ) nằm trong hay ngoài vùng đa giác chuẩn |
| `w_p3_scat` | **Speed vs Power XY Trajectory (EX-08)** | `scatter` | Đồ thị phân tán XY biểu diễn mối tương quan Tốc độ vs Công suất |
| `w_p3_pll` | **Multivariate State Trajectory** | `parallel` | Hệ trục tọa độ song song so sánh quỹ đạo đa biến cùng lúc |
| `w_p3_fft` | **Vibration Frequency Spectrum (FFT)** | `frequency_spectrum` | Phổ tần số rung động biến đổi nhanh FFT giúp phát hiện lỗi bạc đạn/trục quay |
| `w_p3_ohlc` | **Pressure Volatility (OHLC)** | `ohlc` | Biểu đồ nến Open/High/Low/Close theo từng bucket thời gian của áp suất |

---

### 7.3 Hướng dẫn `Dashboard Studio` (`/edit`) — Grid v1 & Canvas v2

#### A. Thiết kế Grid v1 Studio (Click-by-Click)

1. Vào **`Dashboard`** → bấm **`+ New dashboard`** → nhập tên, chọn **`12-column Grid (v1)`** → bấm **Create**.
2. **Thêm Widget:** Kéo hoặc bấm chọn loại widget từ **Widget Palette** (cột trái) để thả vào lưới 12 cột. Kéo góc dưới phải widget để đổi kích thước, kéo thanh tiêu đề để di chuyển vị trí.

![Grid v1 Studio Palette & Inspector](images/06-dashboards/studio-v1-palette-inspector.png)

3. **Cấu hình trong `Inspector` (cột phải) gồm 3 tab:**
   - **`Data`**: Chọn nguồn dữ liệu (`Signal`, `Data Model field`, hoặc biến `$machine`), đặt `Alias`, `Unit`, `Aggregate` (`last`, `avg`, `min`, `max`, `sum`).
   - **`Options`**: Chỉnh tiêu đề, hiển thị badge chất lượng, màu nhấn, thang đo, ngưỡng cảnh báo (`Thresholds`), bảng màu.
   - **`Properties`**: Tạo **Dynamic Property Bindings** (ví dụ đổi màu nền hoặc tiêu đề widget tự động khi giá trị vượt ngưỡng).

![Grid v1 Studio KPI Binding](images/06-dashboards/studio-v1-kpi-binding.png)

4. **Thanh công cụ Studio phía trên:** `Undo`/`Redo`, chọn **`Theme`** (`Light` / `Dark` / preset), cấu hình **`Variables`** (`$machine`), bấm **`Validate`** kiểm tra lỗi cấu hình, **`Save`** lưu nháp, và **`Publish`** để xuất bản cho toàn bộ người dùng xem.

#### B. Thiết kế Canvas v2 Process Mimic Studio (Click-by-Click)

1. Mở hoặc tạo Dashboard chọn **`Process Mimic Canvas (v2)`**.
2. **Thanh công cụ Canvas:** Điều chỉnh `Zoom` (`- / Fit / 100% / +`), bật/tắt lưới (`Grid`) và chế độ bắt dính (`Snap`).
3. **Thêm đối tượng từ `Symbol Palette` (cột trái):**
   - Chọn trong **61 Industrial SVG Symbols** (bồn, bơm, van, ống, cảm biến, thiết bị điện, băng tải, robot, lò nhiệt, đèn báo), hoặc thêm **`Label`**, **`Connector`** (nối giữa các cổng thiết bị), hoặc **`Embed Widget`** (nhúng chart/KPI vào trong sơ đồ).

![Canvas v2 Studio Symbols](images/06-dashboards/studio-v2-canvas-symbols.png)

4. **Cấu hình đối tượng qua `CanvasObjectInspector` (cột phải):**
   - Chọn đối tượng trên canvas → chỉnh tọa độ `X/Y`, kích thước `W/H`, góc xoay `Rotation`, thứ tự lớp (`Bring Forward` / `Send Backward`), nhãn hiển thị, và gắn **Dynamic Bindings** (gán tín hiệu để hiển thị giá trị trực tiếp dưới biểu tượng, đổi màu trạng thái, hoặc kích hoạt hiệu ứng quay/dòng chảy theo dữ liệu thật).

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

Navigation **`Edge`** là cầu nối giữa các nhà máy riêng lẻ (**`Edge`**) và máy chủ tập trung (**`Center`**). Giao diện của Navigation này tự động thích ứng theo vai trò của node.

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

### 8.2 Giao diện `Edge` trên thiết bị Edge

Trên một node **`Edge`**, Navigation thứ 7 gồm 3 mục con:

#### 1. `Center Connection` (`/edge/connection`)

![Edge Center Connection](images/07-edge-center/edge-center-connection.png)

- Hiển thị tên workspace (`My Workspace`), `Installation ID`, dấu vân tay chứng chỉ TLS (`SHA-256 certificate fingerprint`), và trạng thái ghép nối (`Standalone (Unpaired)` hoặc `Paired`).
- **Hướng dẫn ghép nối Edge vào Center (Click-by-Click):**
  1. Trên máy chủ **Center**, vào **Edge → Edge Instances**, bấm **`Generate Center pairing code`** (hoặc **`+ Add Edge`**) để lấy **Center URL** và **Pairing Token**.
  2. Trên máy **Edge**, vào **Edge → Center Connection**, dán **Center URL** và **Pairing Token** vào biểu mẫu ghép nối rồi nhấn **Pair with Center**.
  3. Kiểm tra dấu vân tay TLS khớp với Center → xác nhận hoàn tất.

#### 2. `Synchronization` (`/edge/sync`)

Trang quản lý đồng bộ dữ liệu gồm **3 tab**:

- **Tab `Policies`:** Cấu hình chính sách đồng bộ (`Catalog`, `Latest values`, `Historical telemetry`, `Models`, `Dashboards`), chu kỳ đẩy dữ liệu và băng thông/nén.

![Edge Sync Policies](images/07-edge-center/edge-sync-policies.png)

- **Tab `Progress`:** Theo dõi **Stream Queues** (hàng đợi Store-and-Forward khi mất mạng) và **Contiguous Replication Checkpoints** (mốc sequence đã được Center Dual ACK).

![Edge Sync Progress](images/07-edge-center/edge-sync-progress.png)

- **Tab `Backfill`:** Cho phép gửi yêu cầu **Request Historical Backfill** (đồng bộ bù dữ liệu lịch sử trong một khoảng thời gian quá khứ cụ thể) và theo dõi danh sách **Backfill Jobs**.

![Edge Sync Backfill](images/07-edge-center/edge-sync-backfill.png)

#### 3. `Sync Health` (`/edge/diagnostics`)

![Edge Sync Health](images/07-edge-center/edge-sync-health.png)

- **3 Thẻ tổng quan:** `NODE ROLE` (`EDGE`), `TLS IDENTITY` (chứng chỉ định danh), `REPLICATION STATUS` (tỷ lệ luồng đang online).
- **`Active Link & Security Findings`:** Cảnh báo ngay nếu chứng chỉ thay đổi, sai lệch thời gian NTP hoặc kết nối bị gián đoạn.
- **`Replication Gaps`:** Liệt kê các khoảng hở sequence cần đồng bộ bù.
- **`Quarantined Records`:** Danh sách bản ghi lỗi cấu trúc bị cách ly kèm nút xử lý/khôi phục.

---

### 8.3 Giao diện `Center` trên máy chủ trung tâm

Trên một node **`Center`**, mục con đầu tiên đổi tên thành **`Edge Instances`**, và toàn bộ hệ thống mở rộng sang chế độ quản lý đa nhà máy:

#### 1. `Edge Instances` (`/edge/instances`)

![Center Edge Instances](images/07-edge-center/center-edge-instances.png)

- **4 Thẻ lọc:** `TOTAL PAIRED`, `ONLINE`, `OFFLINE`, `REVOKED`.
- **Nút hành động:** **`Generate Center pairing code`** và **`+ Add Edge`**.
- **Bảng danh sách Edge:** Hiển thị tên Edge (`Plant A Edge`, `Plant B Edge`), vị trí mount trong cây tài sản (`MOUNT`), địa chỉ endpoint, trạng thái kết nối (`ONLINE` / `OFFLINE`), sức khỏe (`HEALTHY`), phiên bản đồng bộ (`UP_TO_DATE · R1`), và `LAST SEEN`.

#### 2. `Edge Detail` (`/edge/instances/:edgeId`) — 5 Tabs quản trị

Khi bấm vào một Edge (ví dụ `Plant A Edge`), màn hình chi tiết mở ra với 5 nút tác vụ (`Refresh`, `Test Connection`, `Pause`, `Rotate Key`, `Revoke`) và **5 Tab**:
- **`Overview`**: Thông tin `Identity & TLS Trust` (Label, Endpoint, Software Version, Protocol, TLS SHA-256) và `Runtime & Catalog Summary` (Local Health, Catalog Revision, Mount Status, Last Seen, Last Catalog Sync).
- **`Resources`**, **`Data`**, **`Dashboards`**, **`Storage`**: Duyệt tài sản, tín hiệu, dashboard và bảng lưu trữ được nhân bản từ riêng Edge đó.

![Center Edge Detail Overview](images/07-edge-center/center-edge-detail-overview.png)

#### 3. Mounted Read-Only Catalog & Cross-Edge Dashboards / Historian

- Khi một Edge được mount vào cây `Factory Model` của Center, toàn bộ **Resources**, **Connections** và **Signals** của Edge đó xuất hiện trong `Hierarchy Structure` và `Signals` kèm nhãn **`Read-only Edge · <Tên Edge>`** (không cho phép sửa/xóa định nghĩa OT từ Center để bảo đảm nguyên tắc một nguồn sự thật tại nhà máy).

![Center Mounted Read-Only Signals](images/07-edge-center/center-mounted-signals-readonly.png)

- Người dùng trên Center có thể kết hợp tín hiệu từ `Plant A Edge` và `Plant B Edge` trên cùng một **Cross-Edge Dashboard** hoặc phân tích chung trong **Historian**!

![Center Cross-Edge Dashboard](images/07-edge-center/center-cross-edge-dashboard.png)

![Center Cross-Edge Historian](images/07-edge-center/center-cross-edge-historian.png)

---

## Chương 9 — Các phân hệ `Coming soon`

Ở phần dưới Sidebar, nhóm **`Coming soon`** giới thiệu 4 phân hệ đang trong lộ trình phát triển thương mại tiếp theo:

| Phân hệ | Mô tả chức năng dự kiến |
| :--- | :--- |
| **`Alarms & Events`** | Quản lý quy tắc cảnh báo ngưỡng động, xác nhận cảnh báo (Acknowledge), phân cấp mức độ nghiêm trọng và thông báo đa kênh |
| **`Analytics`** | Phân tích xu hướng nâng cao, phát hiện bất thường (Anomaly Detection) và bảo trì dự đoán (Predictive Maintenance) |
| **`Reports`** | Lập lịch xuất báo cáo sản xuất/năng lượng tự động theo ca, ngày, tuần dưới dạng PDF/Excel |
| **`Administration`** | Quản trị đa người dùng (RBAC), phân quyền theo Site/Line, quản lý API Keys và cấu hình hệ thống nâng cao |

---

## Chương 10 — Quy trình vận hành chuẩn, Xử lý sự cố & Bảng thuật ngữ

### 10.1 Quy trình vận hành chuẩn (End-to-End Playbooks)

- **Playbook A — Đưa một máy mới vào giám sát lần đầu (10 phút):**
  1. Vào **Factory Model → Hierarchy Structure** tạo node `Machine` mới dưới `Line` tương ứng.
  2. Vào **Data Collector → Add Data**, chọn máy vừa tạo (Bước 1) → chọn/tạo `Connection` (Bước 2) → nhập địa chỉ thanh ghi/topic & lấy mẫu (Bước 3) → tích chọn các trường & đặt `Unit` (Bước 4) → hoàn tất (Bước 5).
  3. Vào **Data Collector → Signals** xác nhận tất cả tín hiệu vừa tạo đều hiện màu xanh **`Good`**.
  4. Vào **Data Models** → chọn model mẫu gần nhất → bấm `⋮` → **`Duplicate to machines…`** chọn máy mới để tự động có ngay JSON Model chuẩn hóa.
  5. Vào **Historian & Storage → Storage Management** → **`+ Create ▾ → Bulk create subtables`** để tạo subtables lưu trữ lịch sử cho máy mới.
  6. Mở **Dashboard** (`Line Overview`, `Energy Monitoring`, `Machine Condition`) để kiểm tra dữ liệu hiển thị ngay trên màn hình vận hành.

### 10.2 Bảng xử lý sự cố thường gặp (Troubleshooting)

| Triệu chứng gặp phải | Nguyên nhân phổ biến | Cách kiểm tra & khắc phục |
| :--- | :--- | :--- |
| Tín hiệu hiển thị **`Stale`** | Thiết bị OT không gửi giá trị mới vượt quá ngưỡng `Stale after` (giây) | Kiểm tra kết nối tại `/collector/connections` bằng **`Test connection`**; kiểm tra chu kỳ poll hoặc tăng `Stale after` trong `Signal Edit` |
| Tín hiệu hiển thị **`Bad`** hoặc **`No data`** | Sai địa chỉ thanh ghi/NodeId/JSON path hoặc thiết bị mất nguồn | Vào `Signal Inspector` xem chi tiết lý do lỗi (`Quality reason`), kiểm tra lại địa chỉ nguồn hoặc firewall tới PLC/Broker |
| Subtable TDengine báo **`paused`** | Subtable đang ở trạng thái `PAUSED` (ví dụ chưa kích hoạt sự kiện ghi) | Vào **Storage Management → Objects table**, mở menu `⋮` trên subtable → chọn `Manage…` để `Resume` nếu muốn ghi dữ liệu |
| Dashboard hiển thị **`No data`** trên widget | Biến mẫu (`$machine`) chưa chọn đúng máy hoặc khung `Time range` không có dữ liệu | Chọn lại giá trị ở thanh Variable phía trên Dashboard, hoặc đổi `Time range` sang `Last 1h` / `Last 24h` |
| Edge báo **`Offline`** trên Center | Mất kết nối mạng giữa nhà máy và Center hoặc chứng chỉ TLS chưa tin cậy | Kiểm tra `/edge/diagnostics` (`Sync Health`) trên cả Edge và Center; hàng đợi Store-and-Forward sẽ tự động đồng bộ bù khi có mạng trở lại |

### 10.3 Bảng thuật ngữ (Glossary)

- **Resource (Tài nguyên):** Một thực thể vật lý hoặc logic trong cây `Factory Model` (`Site`, `Area`, `Line`, `Machine`).
- **Connection (Kết nối):** Cấu hình giao tiếp tới một nguồn dữ liệu OT (`HTTP`, `MQTT`, `Modbus TCP`, `OPC UA`, `WebSocket`).
- **Signal (Tín hiệu):** Một biến dữ liệu đơn lẻ được thu thập từ `Connection` và gắn vào một `Resource`.
- **Data Model:** Cấu trúc JSON body động tổng hợp nhiều `Signal` và `Calculated Rule` theo chu kỳ lấy mẫu.
- **Supertable / Subtable (TDengine):** `Supertable` là bảng khuôn mẫu định nghĩa cột giá trị (`Columns`) và thẻ phân loại (`Tags`); `Subtable` là bảng con thực tế chứa dữ liệu chuỗi thời gian cho từng máy/biến cụ thể.
- **Store-and-Forward & Dual ACK:** Cơ chế Edge lưu tạm dữ liệu vào hàng đợi nội bộ khi mất kết nối Center, sau đó đẩy lên và chỉ xóa/đánh dấu hoàn tất khi Center xác nhận đã lưu an toàn.
