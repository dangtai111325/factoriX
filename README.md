# FactoriX IIoT Platform

FactoriX là nền tảng IIoT dạng **appliance tại nhà máy**: thu thập dữ liệu từ thiết bị OT (Modbus TCP, OPC UA, MQTT, HTTP, WebSocket), chuẩn hóa thành tín hiệu (Signals) gắn với cây tài sản ISA-95, tổng hợp thành Data Models v2, lưu lịch sử chuỗi thời gian trong TDengine và hiển thị trực tiếp trên Web Console (Overview, Historian, Dashboard Studio).

## Triển khai phân tán từ mã nguồn hiện tại

Xem [vận hành Edge và Center](wiki/van-hanh-edge-center.md) để chọn vai trò, quản lý cây tài sản và so sánh nhiều nguồn trên một dashboard. Xem [quy trình nghiệm thu](harness/runbooks/edge-center-acceptance.md) để kiểm tra sau khi thay đổi phiên bản. Mã nguồn đang phát triển cho v1.1.0. [Tích hợp dữ liệu và báo cáo](wiki/tich-hop-du-lieu.md) hướng dẫn cấp quyền, đọc lịch sử, chuyển sự kiện và kiểm tra tệp. [Sổ tay Web Console](wiki/thao-tac-web-console.md#quản-trị-cảnh-báo-và-báo-cáo) hướng dẫn cảnh báo, báo cáo và quản trị. Xem mục tải bên dưới để kiểm tra bản Demo Preview đã phát hành và SHA của từng gói.

## Phiên bản 1.1.0

- [Bắt đầu với hai Edge và một Center](wiki/van-hanh-edge-center.md). Dùng **Knowledge Graph** để duyệt tài sản, mở tín hiệu cần xem hoặc định vị trực tiếp bằng **View in graph**.
- [Thao tác trên Web Console](wiki/thao-tac-web-console.md) với lưới và danh sách, trường Model thu gọn, chẩn đoán tín hiệu, cảnh báo và báo cáo.
- [Tích hợp dữ liệu](wiki/tich-hop-du-lieu.md) qua API, WebSocket, MQTT và webhook theo phạm vi từng ứng dụng. Kiểm tra quyền chuyển tiếp khi nguồn thuộc Edge khác.
- **Cài mới hoặc lập kế hoạch nâng cấp có khôi phục.** Phiên bản này dùng schema `0040_output_policy`. Agent không thể cập nhật trực tiếp từ bản 1.0.0 khác schema. Giữ gói cũ, kiểm thử khôi phục và kiểm tra kế hoạch chuyển dữ liệu trước khi thay đổi máy hiện có.

## Tải bộ cài · Demo Preview

[Tải bản mới nhất đã phát hành](https://github.com/dangtai111325/factoriX/releases/latest) · [Lịch sử phát hành](https://github.com/dangtai111325/factoriX/releases) · [Bản v1.0.0](https://github.com/dangtai111325/factoriX/releases/tag/v1.0.0)

Trong mục **Assets**, chọn `FactoriX-IIoT-Platform-<version>-windows-x64.zip` hoặc `FactoriX-IIoT-Platform-<version>-linux-x64.zip` và tải tệp `.sha256` cùng tên. Hai ZIP chứa cùng bộ cài đa nền tảng. Đọc hướng dẫn `-install.md` của đúng phiên bản.

1. Windows: chuẩn bị Docker Desktop ở chế độ Linux containers. Linux: chuẩn bị Docker Engine và Compose v2.
2. Tải đúng bộ cài, đối chiếu SHA-256, giải nén toàn bộ ZIP. Chạy `Setup-Windows.exe` hoặc `bash setup-linux.sh`. Cần Internet để tải ba image phụ thuộc chính thức.
3. Theo Setup Wizard, mở **Continue setup**, chọn **EDGE** hoặc **CENTER**, tạo tài khoản quản trị và vào Web Console. Với Linux không desktop, làm theo [hướng dẫn cài và tunnel](wiki/README.md#online-install).

**Demo Preview** dùng để đánh giá. Bộ cài online mới hỗ trợ cập nhật ứng dụng có chữ ký. Đối chiếu SHA-256 và commit của từng gói trên [GitHub Releases](https://github.com/dangtai111325/factoriX/releases). Bản 1.0.0 đời đầu từ `ef5e46b` không có Agent. Xem [hướng dẫn cập nhật](wiki/README.md#software-updates) và [quy trình phát hành](harness/runbooks/ota-release.md).

[Wiki người dùng](wiki/README.md) · [Tài liệu kỹ thuật và ADR](docs/README.md) · [Harness cho kỹ sư và agent](harness/START_HERE.md)

---

## Mục lục
1. [Tổng quan sản phẩm & bản đồ chức năng](#1-tổng-quan-sản-phẩm--bản-đồ-chức-năng)
2. [Kiến trúc triển khai](#2-kiến-trúc-triển-khai)
3. [Luồng dữ liệu end-to-end](#3-luồng-dữ-liệu-end-to-end)
4. [Control plane & cấu hình](#4-control-plane--cấu-hình)
5. [Data Models v2](#5-data-models-v2)
6. [Storage & Historian](#6-storage--historian)
7. [Dashboard Studio](#7-dashboard-studio)
8. [Chất lượng & độ tươi dữ liệu](#8-chất-lượng--độ-tươi-dữ-liệu)
9. [Bảo mật](#9-bảo-mật)
10. [Vận hành (Runbook)](#10-vận-hành-runbook)
11. [Phát triển](#11-phát-triển)
12. [Dữ liệu vận hành thực tế (PC03)](#12-dữ-liệu-vận-hành-thực-tế-pc03)
13. [Thuật ngữ](#13-thuật-ngữ)
14. [Nghiệm thu & phát hành](#14-nghiệm-thu--phát-hành)

---

## 1. Tổng quan sản phẩm & bản đồ chức năng

```mermaid
flowchart LR
    LOGIN["/setup · /login · /register"] --> SHELL["Web Console"]
    SHELL --> OV["Overview"]
    SHELL --> FM["Asset Model"]
    FM --> HS["Asset Hierarchy"]
    FM --> KG["Knowledge Graph"]
    SHELL --> DC["Data Collector"]
    DC --> CN["Connections"]
    DC --> SG["Signals"]
    CN --> AD["Add Data wizard"]
    SHELL --> DM["Data Models"]
    SHELL --> HSTG["Historian & Storage"]
    HSTG --> SM["Storage Management"]
    HSTG --> HI["Historian"]
    SHELL --> DB["Dashboard"]
    SHELL --> ED["Edge"]
    ED --> EC["Center Connection"]
    ED --> EI["Edge Instances"]
    ED --> ES["Synchronization"]
    SHELL --> IN["Integrations"]
    SHELL --> AL["Alarms"]
    SHELL --> RP["Reports"]
    SHELL --> AM["Administration"]
    SHELL --> CS["Analytics · Coming soon"]
```

| Mục menu (Sidebar) | Route | Chức năng chính | Backend chính |
|---|---|---|---|
| **Overview** | `/overview` | KPI nhà máy, trạng thái bộ thu thập (`collector_status`) và thu thập dữ liệu (`data_collection_status`), sức khỏe kết nối, bảng giá trị mới nhất, lỗi gần đây | `GET /api/v1/overview`, `WS /stream` |
| **Asset Model → Asset Hierarchy** | `/factory/structure` (alias `/assets/structure`) | Cây tài sản ISA-95 (Enterprise → Site → Area → … → Machine): thêm, di chuyển, lưu trữ (archive) tài nguyên | `resources`, `resource_types`, `hierarchy_templates` |
| **Asset Model → Knowledge Graph** | `/factory/graph` (alias `/assets/graph`) | Đồ thị quan hệ giữa tài nguyên, tín hiệu, kết nối, model; mở rộng lân cận theo `depth` | `GET /api/v1/graph/*`, `resource_relations` |
| **Data Collector → Connections** | `/collector/connections` | Kết nối OT (5 giao thức), cấu hình job, commissioning (kiểm tra kết nối/đọc thử), tạm dừng/tiếp tục, sức khỏe | `connections`, `acquisition_jobs`, `commissioning_jobs` |
| **Add Data** (từ Connections) | `/collector/add-data` | Wizard khai báo trường nguồn (`source_fields`) và tạo tín hiệu + binding hàng loạt | `source_fields`, `signal_definitions`, `signal_bindings` |
| **Data Collector → Signals** | `/collector/signals` | Danh mục tín hiệu, giá trị trực tiếp, Signal Inspector (sparkline 15 phút, chất lượng, độ tươi), sửa hàng loạt | `signal_definitions`, `latest_signal_state`, operational history |
| **Data Models** | `/models` | Danh mục và trình dựng Data Model v2 (body JSON, mapping/calculated field, Custom Rules), xem body trực tiếp | `output_groups`, `model_state`, `model_snapshots` |
| **Historian & Storage → Storage Management** | `/historian/storage` (+ `/create`, `/bulk`, `/edit/:objectId`, `/object/:objectId`) | Quản lý đối tượng TDengine (Database / Supertable / Subtable), binding nguồn, chế độ ghi, topology thực tế vs mong muốn, PostgreSQL Explorer chỉ đọc | `storage_*`, `/api/v1/storage/td/*`, `/api/v1/storage/pg/*` |
| **Historian & Storage → Historian** | `/historian/historian` | Truy vấn lịch sử nhiều series, sự kiện chất lượng, saved views, export CSV | `/api/v1/historian/*`, `saved_queries`, `export_jobs` |
| **Dashboard** | `/dashboards`, `/dashboards/:id`, `/dashboards/:id/edit` | Dashboard Studio: dashboard chỉ đọc tự dựng từ signals và trường Data Model | `/api/v1/dashboards/*` |
| **Edge → Center Connection** (chỉ role `EDGE`) | `/edge/connection` | Trạng thái ghép Center, mã ghép, phạm vi chia sẻ, TLS identity của node | `/api/v1/installation`, `/api/v1/sync/*`, `/api/v1/replication/*` |
| **Edge → Edge Instances** (role `CENTER`) | `/edge/instances`, `/edge/instances/:edgeId` | Quản lý liên kết, gắn nhánh và xem bản sao theo nguồn | `/api/v1/fleet/*` |
| **Edge → Synchronization** (cả hai vai trò) | `/edge/sync` | Xem tiến độ, lịch sử cần bù và tình trạng đồng bộ. Center chọn chính sách nhận trong giới hạn chia sẻ của Edge. | `peer_trust`, `replication_*` |
| **Integrations** | `/integrations/explorer`, `/integrations/applications`, `/integrations/outputs`, `/integrations/deliveries` | Quản lý quyền, đọc dữ liệu bằng API v1, MQTT và webhook | `/api/v1/integrations/*`, `/api/integration/v1/*` |
| **Alarms** | `/alarms/active`, `/alarms/history`, `/alarms/rules` | Sự cố theo máy nguồn, xác nhận, lịch sử và quy tắc | `/api/v1/alarms/*` |
| **Reports** | `/reports/library`, `/reports/generated`, `/reports/schedules` | Mẫu, lịch, ca, kết quả theo phiên bản và tải PDF/CSV | `/api/v1/reports/*` |
| **Administration** | `/administration/users`, `/administration/audit`, `/administration/settings`, `/administration/health`, `/administration/software-updates` | Tài khoản, quyền, nhật ký, chẩn đoán và cập nhật | `/api/v1/admin/*`, `/api/v1/audit-events`, `/api/v1/system/*` |
| *Coming soon* | `/analytics` | Trang chờ | — |

Ghi chú: các URL cũ (`/signals`, `/acquisition/*`, `/historian/explorer`, `/historian/catalog`, …) được chuyển hướng về route mới, giữ nguyên query string; route lạ hiển thị Not Found (`apps/web/src/App.tsx`). Mọi trang trừ Overview được tải lười (code-split). Mục menu **Edge** chỉ hiện theo capability của role: `Center Connection` khi `can_pair_as_edge` (EDGE), `Edge Instances`/`Synchronization` khi `can_manage_fleet` (CENTER).

---

## 2. Kiến trúc triển khai

Một appliance = Docker Compose project **`factoriX`** (`docker-compose.yml`), 4 container trên network bridge `factorix-net`. Appliance mở **hai cổng**: `8080` (console/API) và `8443` (peer listener TLS cho ghép cặp/replication giữa các installation); PostgreSQL, RabbitMQ, TDengine chỉ bind `127.0.0.1`. Khi chạy image đơn lẻ với `FACTORIX_DATABASE_URL` trống hoặc trỏ `127.0.0.1`, entrypoint tự `initdb` **PostgreSQL 17 nhúng** tại `/data/pg` thay vì dùng container `factorix-postgres`.

```mermaid
flowchart TB
    USER["Trình duyệt / người vận hành"] -->|"HTTP :8080"| APP
    OT["Thiết bị OT / nguồn dữ liệu"] <-->|"Modbus TCP · OPC UA · MQTT · HTTP · WebSocket"| APP

    subgraph NET["Docker network factorix-net (bridge)"]
        subgraph APP["factorix-appliance · image factorix:latest · :8080 console/API · :8443 TLS peer"]
            UV["uvicorn factorix.transport.app<br/>REST /api/v1 · WS /stream · SPA<br/>Data Model engine · Recording dispatcher"]
            ING["python -m factorix.ingestion<br/>(chỉ role EDGE)"]
            ACQ["python -m factorix_acquisition<br/>(chỉ role EDGE)"]
        end
        PG[("factorix-postgres<br/>postgres:17-alpine<br/>127.0.0.1:5432")]
        RMQ[["factorix-rabbitmq<br/>rabbitmq:4.4-management-alpine<br/>127.0.0.1:5672 · 15672"]]
        TD[("factorix-tdengine<br/>tdengine/tsdb:3.4.3.9<br/>127.0.0.1:6041")]
    end

    APP --- V1[("volume factorix-data → /data")]
    PG --- V2[("volume factorix-pg-data")]
    RMQ --- V3[("volume factorix-rmq-data")]
    TD --- V4[("volume factorix-td-data")]

    UV --> PG
    UV --> TD
    UV -->|"queue depth (management API)"| RMQ
    ING --> PG
    ING --> TD
    ING --> RMQ
    ACQ --> PG
    ACQ --> RMQ
```

| Thành phần | Chi tiết |
|---|---|
| `factorix` (container `factorix-appliance`) | Build từ `Dockerfile` (Node 22 build web → Python 3.12 runtime). `infrastructure/docker/entrypoint.sh`: chờ PostgreSQL (hoặc `initdb` PostgreSQL 17 nhúng tại `/data/pg`), chạy `alembic upgrade head`, bảo đảm identity TLS tại `/data/tls` (`server.crt`, `server.key`, `fingerprint.sha256`), đọc `installation_profile.role`, rồi chạy **hai** uvicorn: `8080` (REST/WS/SPA, có background worker) và `8443` (TLS, worker tắt). Role `EDGE` giám sát `factorix_acquisition` + `factorix.ingestion` (tự khởi động lại với backoff); nếu thiếu `FACTORIX_RABBITMQ_URL` hoặc `FACTORIX_TDENGINE_DSN` thì **từ chối khởi động worker**, log lỗi và thử lại mỗi 5 s (API `8080`/`8443` vẫn lên). Role `CENTER` tắt hẳn thu thập/ghi nhận cục bộ. |
| `factorix-postgres` | Control plane. Tuning trong compose (`shared_buffers=512MB`, `max_wal_size=2GB`, …). |
| `factorix-rabbitmq` | Truyền tải bền vững (quorum queues). Management UI `127.0.0.1:15672`. |
| `factorix-tdengine` | Lịch sử chuỗi thời gian, truy cập qua taosAdapter WebSocket `:6041`. |
| `depends_on` | Appliance chỉ khởi động khi 3 container còn lại `healthy` (healthcheck: `pg_isready`, `rabbitmq-diagnostics ping`, ping taosAdapter). |
| Vai installation | `installation_profile.role` ∈ {`EDGE`, `CENTER`} (`apps/center/src/factorix/application/installation/capabilities.py`), quyết định capability: EDGE thu thập OT, ghép cặp, chạy model cục bộ; CENTER quản fleet, enterprise, mirror. `FACTORIX_COLLECTOR_MODE=edge` là **legacy và bị bỏ qua** — daemon `factorix_edge` đã ngừng; `/api/v1/edge-sync/*` luôn trả `410 EDGE_SYNC_DISABLED` bất kể cấu hình. |

---

## 3. Luồng dữ liệu end-to-end

### 3.1 Đường đi của một quan sát tại Edge

```mermaid
sequenceDiagram
    autonumber
    participant DEV as Thiết bị OT
    participant ACQ as Acquisition connector + publisher
    participant SP as Spool SQLite
    participant RMQ as RabbitMQ ingress exchange
    participant ING as Edge ingestion worker
    participant TD as TDengine
    participant PG as PostgreSQL
    participant API as Edge API hub
    participant WEB as Trình duyệt

    DEV->>ACQ: poll / subscribe (job interval, monitored items, topic)
    ACQ->>ACQ: decode + map thành CanonicalObservation (event_uid, data_epoch, config_revision)
    ACQ->>RMQ: publish batch envelope v2, routing key telemetry.live.v1.tenant (≤ 12 s tuổi)
    RMQ-->>ACQ: publisher confirm
    alt RabbitMQ không truy cập được
        ACQ->>SP: ghi tạm (PENDING)
        SP->>RMQ: replay sau khi broker hồi phục (routing key telemetry.v1.tenant)
    end
    RMQ->>ING: deliver (live.q hoặc ingest.q, prefetch 32 / 8)
    ING->>ING: decode, epoch fence, dedup event_uid, validate, formulas, recording policy
    ING->>TD: ghi operational history + managed storage rows
    TD-->>ING: commit bền vững
    ING->>PG: upsert latest_signal_state + NOTIFY factorix_stream_events
    ING->>RMQ: ACK (chỉ sau commit TDengine)
    PG-->>API: NOTIFY bridge
    API->>API: đánh giá freshness / effective status (FreshnessService)
    API->>WEB: WS /stream frame type latest
```

Những điểm then chốt (ADR-001, ADR-005, ADR-006, ADR-007; hợp đồng `obs-batch` và `live-stream` ở `docs/README.md` Phần III):
- **Acquisition** (`apps/acquisition`) đọc cấu hình thẳng từ PostgreSQL, không có HTTP giữa các tiến trình. Một advisory lock PostgreSQL (`FACTORIX_ACQUISITION_LOCK_KEY`) bảo đảm chỉ một bộ thu thập poll thiết bị.
- **Hai lane**: exchange topic `factorix.telemetry.ingress` → `factorix.telemetry.live.q` (binding `telemetry.live.v1.*`, quan sát không quá 12 s tuổi khi publish) và `factorix.telemetry.ingest.q` (binding `telemetry.v1.*`, dữ liệu cũ hơn/replay). Hàng đợi quorum, `x-overflow: reject-publish`, `x-delivery-limit` 5; message lỗi lặp lại đi qua `factorix.telemetry.dlx` vào `factorix.telemetry.dlq`.
- **Chống trùng tại Edge** dùng `event_uid`. Hệ thống loại dữ liệu thuộc `data_epoch` cũ sau Clear Telemetry.
- **ACK sau commit**: ingestion chỉ ACK khi TDengine đã ghi bền vững, nên TDengine dừng thì message ở lại RabbitMQ, không mất.
- **Live push**: hub của API gộp (coalesce) frame theo tín hiệu/model, gửi `heartbeat` mỗi 5 s; client không nhận frame nào trong 15 s thì coi push không sống và chuyển sang polling REST.

### 3.2 Replay & back-pressure

```mermaid
flowchart LR
    subgraph ACQP["Acquisition publisher"]
        RAM["RAM queue live<br/>(tối đa 50 000 quan sát)"]
        RP["ReplayPump<br/>(background task)"]
        RC["ReplayController<br/>AIMD 50 → 2000 obs/s"]
    end
    SPOOL[("spool.sqlite<br/>PENDING rows")]
    LIVEQ[["live.q"]]
    INGQ[["ingest.q"]]
    CEN["Edge ingestion<br/>prefetch live 32 · replay 8"]

    RAM -->|"ưu tiên"| LIVEQ
    SPOOL --> RP --> INGQ
    RC -->|"rate"| RP
    LIVEQ -->|"ready depth ≤ 20"| RC
    INGQ -->|"ready depth ≤ 10"| RC
    LIVEQ --> CEN
    INGQ --> CEN
```

- **Khi nào có spool**: chỉ khi RabbitMQ thực sự không truy cập được (lỗi kết nối/confirm). Hàng đợi đầy (`reject-publish`) hay chậm thì tạo **back-pressure** chặn job phát (có giới hạn thời gian) thay vì ghi SQLite (`publisher.py`, `spool.py`).
- **Replay live-first** (`apps/acquisition/src/factorix_acquisition/replay.py`): `ReplayController` là bộ giới hạn tốc độ AIMD — khởi đầu `FACTORIX_REPLAY_INITIAL_OBS_S` (mặc định 500), +250 obs/s mỗi giây khỏe, trần `FACTORIX_REPLAY_MAX_OBS_S` (mặc định code 2000, nhưng `docker-compose.yml` đặt **300** nên stack phát hành chặn ở 300 obs/s; khởi đầu thực tế `min(500, 300) = 300`), giảm một nửa khi nghẽn, dừng 15 s khi live publish lỗi. Nó chỉ dùng phần công suất dư: dừng khi lane live chậm (tuổi đầu hàng RAM > 2 s, backlog > 1000, confirm EWMA > 1 s) hoặc khi Center chưa theo kịp — đọc **số message ready** của `live.q` (> 20) và `ingest.q` (> 10) mỗi 2 s.
- **Vì sao prefetch 8 / 32** (`FACTORIX_RABBITMQ_PREFETCH=8`, `FACTORIX_RABBITMQ_LIVE_PREFETCH=32`): độ sâu đọc bằng passive declare chỉ đếm message **ready**, không đếm message đã giao nhưng chưa ACK. Trước đây Center prefetch 128/256 envelope nên backlog nằm ở trạng thái unacked, replay "không thấy" và chạy trần 2000 obs/s khoảng 10 phút sau mỗi lần khởi động lại, làm dữ liệu live trễ 5–17 s. Prefetch nhỏ giữ backlog ở trạng thái ready để bộ điều tốc thấy và hãm replay (Phần III của `docs/README.md`, CT-21).
- **Giới hạn spool**: `FACTORIX_SPOOL_MAX_BYTES` (512 MiB), `FACTORIX_SPOOL_MAX_PENDING` (1 000 000), `FACTORIX_SPOOL_MAX_ATTEMPTS` (10), `FACTORIX_SPOOL_TTL_HOURS` = 0 (không hết hạn). Vượt giới hạn: từ chối nhận thêm và ghi nhận gap, không xóa hàng đang chờ.

### 3.3 Từ Edge tới Center

- **Cấu hình và quyền** do nơi sở hữu quản lý. Edge gửi catalog trong phạm vi cho phép. Center gắn nhánh vào cây chung và nhận các thay đổi đã xác nhận. Danh tính gồm cả hệ thống gốc, không phụ thuộc vào tên. Gỡ một máy ở nhà máy không xóa máy trùng tên ở nơi khác.
- **Live** chuyển ảnh chụp trạng thái ban đầu và các thay đổi qua WSS sau khi hai đầu xác nhận. Có thể gộp các lần đọc liên tiếp. Trạng thái online, thời gian thu và thời điểm thay đổi giá trị có ý nghĩa riêng.
- **Lịch sử** dùng hàng đợi bền vững, xử lý theo định danh sự kiện, quyền và epoch. Kiểm tra cả checkpoint đã áp dụng và dữ liệu đọc lại ở đích. Tín hiệu LATEST không tự có toàn bộ lịch sử ở Center. Lưu định kỳ tại Center theo dữ liệu nhận được là một nguồn lịch sử riêng.
- **Phân tích** hỗ trợ dashboard và mô hình ở Center lấy đầu vào từ nhiều Edge. Mô hình strict kiểm tra nguồn, đơn vị, tuổi và độ lệch của các mẫu. Nếu đầu vào không hợp lệ, kiểm tra trạng thái và lý do trước khi đọc kết quả tổng hợp.

Xem [hợp đồng đồng bộ](harness/knowledge/domains/replication-edge.md) và [độ mới dữ liệu](harness/knowledge/domains/live-freshness.md).

---

## 4. Control plane & cấu hình

PostgreSQL là nơi **duy nhất** lưu cấu hình; chỉ API ghi cấu hình, acquisition và ingestion chỉ đọc (ADR-008, ADR-017; hợp đồng `config-revision` ở `docs/README.md` Phần III). Lược đồ gốc: `infrastructure/postgres/001_schema.sql` (migration `0001`), mở rộng bởi migration `0002`–`0040`.

```mermaid
erDiagram
    tenants ||--o{ sites : has
    tenants ||--o{ resources : owns
    resource_types ||--o{ resources : types
    resources ||--o{ resources : parent_id
    resources ||--o{ resource_relations : from_id
    relation_types ||--o{ resource_relations : types
    sites ||--o{ connections : hosts
    secret_store |o--o{ connections : secret_ref
    connections ||--o{ acquisition_jobs : runs
    acquisition_jobs ||--o{ source_fields : reads
    resources ||--o{ signal_definitions : carries
    signal_definitions ||--o{ signal_bindings : bound_by
    source_fields ||--o{ signal_bindings : feeds
    signal_definitions ||--o| formula_definitions : calculated_by
    signal_definitions ||--o| latest_signal_state : latest
    output_groups ||--o{ model_refs : references
    output_groups ||--o| model_state : current_body
    storage_objects ||--o{ storage_bindings : subtable_id
    signal_definitions |o--o{ storage_bindings : records
    output_groups |o--o{ storage_bindings : records
    dashboards ||--o{ dashboard_revisions : publishes
    tenants ||--o| telemetry_generations : active_epoch
```

| Nhóm | Bảng chính | Ghi chú |
|---|---|---|
| Định danh | `tenants`, `sites`, `admin_accounts`, `sessions`, `password_reset_codes`, `login_throttle` | Giữ ít nhất một Administrator đang hoạt động trong mỗi tenant |
| Asset Model | `resource_types`, `resources` (`parent_id`, `path_code`), `relation_types`, `resource_relations`, `type_adjacency`, `hierarchy_templates`, `hierarchy_views` | Cây ISA-95 linh hoạt (migration `0005_flexible_hierarchy_area`) |
| Collector | `connections` (protocol `modbus_tcp`/`opcua`/`mqtt`/`http`/`websocket`; status `DRAFT`/`ACTIVE`/`PAUSED`/`ARCHIVED`; `health`), `acquisition_jobs`, `source_fields`, `signal_definitions`, `signal_bindings`, `mapping_definitions`, `formula_definitions`, `formula_dependencies`, `secret_store` (mã hóa Fernet bằng `FACTORIX_DATA_KEY`), `commissioning_jobs` | |
| Data Models | `output_groups` (`spec_json`, `sample_ms`, `state` RUNNING/PAUSED, `status` ACTIVE/ARCHIVED), `output_group_members`, `model_refs`, `model_templates`, `model_state`, `model_snapshots`, `model_events` | |
| Storage | `storage_objects`, `storage_object_drafts`, `storage_bindings`, `storage_operations`, `storage_physical_registry`, `storage_record_outbox`, `storage_field_state`, `storage_bulk_jobs`, `storage_designs`/`storage_design_versions`/`storage_datasets`/`storage_field_bindings`/`storage_recording_policies`/`storage_dependencies` (mô hình logic cũ) | |
| Runtime | `latest_signal_state`, `collector_runtime_status`, `telemetry_generations`, `observation_quarantine`, `audit_events`, `export_jobs`, `saved_queries` | |
| Dashboards | `dashboards`, `dashboard_revisions`, `dashboard_templates` | Migration `0013_dashboard_studio` |
| Edge–Center | `installation_profile`, `peer_trust`, `pairing_sessions`, `replication_*` | Migration 0016 bỏ bảng `edge_nodes`. Endpoint fleet/release cũ trả `410 LEGACY_EDGE_RETIRED` |
| Tích hợp | `integration_applications`, `integration_credentials`, `integration_model_fields`, `integration_outputs`, `integration_deliveries`, `integration_metrics` | Quyền ứng dụng, định danh trường, đích gửi và số đo |
| Cảnh báo và báo cáo | `alarm_rules`, `alarm_incidents`, `alarm_transitions`, `report_templates`, `report_schedules`, `report_runs`, `report_artifacts` | Sự cố theo máy nguồn và kết quả báo cáo theo phiên bản |

**Config revision**: acquisition đọc snapshot cấu hình trong một transaction `REPEATABLE READ READ ONLY` (connections không ARCHIVED, jobs, source fields, binding đang hiệu lực, formula PUBLISHED, epoch), tính `structure_sha256`; `revision` được **suy ra** (không lưu trong bảng) và tăng khi digest đổi. Snapshot hợp lệ cuối cùng được lưu file LKG (`FACTORIX_LKG_CONFIG_PATH`, đã bỏ secret) để khởi động khi PostgreSQL chưa sẵn sàng. Kích hoạt đọc lại: NOTIFY `factorix_config_changed` / `factorix_epoch_changed` / `factorix_commissioning` (payload chỉ là gợi ý), poll 10 s, mỗi lần LISTEN kết nối lại. Revision áp dụng được đóng dấu lên mỗi quan sát (`config_revision`).

---

## 5. Data Models v2

Data Model là một **body JSON có thứ tự** được tính lại định kỳ từ giá trị mới nhất của các tín hiệu (`modules/data_models.py`, `modules/models_engine.py`, `domain/body.py`, `domain/rules.py`).

```mermaid
flowchart LR
    SPEC["spec_json (version 2)<br/>object / array / field"] --> COMP["compile_spec"]
    LATEST["Giá trị mới nhất + freshness<br/>(TDengineLiveStateProvider / latest_signal_state)"] --> EVAL
    COMP --> EVAL["evaluate_detailed<br/>mapping + calculated (Custom Rules)"]
    EVAL --> MS[("model_state<br/>body hiện tại")]
    EVAL --> SNAP[("model_snapshots<br/>vòng mẫu gần đây")]
    EVAL --> PUSH["WS /stream<br/>model_body"]
    EVAL --> REC["storage_record_outbox<br/>(trường đang được ghi)"]
```

- **Cấu trúc**: `spec` là cây `{"version": 2, "root": {"type": "object", "children": [...]}}`. Node `object` có con có khóa, `array` có con không khóa, `field` sinh một giá trị theo `mode`: `mapping` (giá trị hợp lệ mới nhất của một tín hiệu) hoặc `calculated` (Custom Rule). Kiểu giá trị: `auto`, `float`, `int`, `string`, `bool`, `timestamp`, `json`. Giới hạn: sâu 16 cấp, tối đa 2000 trường (`domain/body.py`). `output_groups.spec_json` lưu spec dạng **JSONB**; body đã tính lưu ở `model_state.body_text` dạng **TEXT có thứ tự** (không phải JSONB) để giữ thứ tự khóa.
- **Custom Rules** (`domain/rules.py`): hàm số học/toán học và hàm thời gian như `value_at`, `ts`, `latest_ts`, `now` (danh sách đầy đủ: `GET /api/v1/data-models/rules/functions`).
- **Engine**: một scheduler nền trong tiến trình API là nơi duy nhất ghi trạng thái model. Mỗi model `RUNNING` được lấy mẫu mỗi `sample_ms` (độc lập với collector): đọc giá trị mới nhất của mọi tín hiệu tham chiếu (tín hiệu STALE/PAUSED giữ giá trị cuối, BAD giữ giá trị tốt cuối; chất lượng trường phản ánh tình trạng), tính body, ghi `model_state`, nối vào `model_snapshots`, đẩy `{"type": "model_body", group_id, body, sampled_at, errors}` tới client đã subscribe sau khi commit. Body được phát mỗi chu kỳ kể cả khi không đổi (heartbeat). Engine có ngân sách thời gian mỗi vòng; model chưa kịp sẽ được lấy mẫu ở vòng sau.
- **Formula tín hiệu** (khác Data Model): `formula_definitions` PUBLISHED được ingestion tính **đồng bộ** khi quan sát đầu vào được ghi (độ sâu giới hạn, `application/ingestion/formulas.py`), tạo quan sát tính toán của tín hiệu đích.
- **Tham chiếu & tác động**: `model_refs` đánh chỉ mục mọi tín hiệu/tài nguyên mà model dùng (cập nhật khi lưu) cho tra cứu "signal được dùng ở đâu".

---

## 6. Storage & Historian

### 6.1 Bố cục TDengine

```mermaid
flowchart TB
    TDI["TDengine instance"] --> DB["Database fx_t_ + tenant uuid hex<br/>(PRECISION us, CACHEMODEL last_row)"]
    DB --> OP["Operational STables (hệ thống)<br/>op_float64 · op_int64 · op_bool · op_string · op_json"]
    OP --> OPS["Subtable op_ + kiểu + _ + signal hex<br/>(một bảng / tín hiệu)"]
    DB --> MSS["STable model_snapshots"]
    DB --> USR["Supertable do người dùng tạo<br/>(Storage Management)"]
    USR --> SUB["Subtable USING STable TAGS(...)<br/>binding tới signal / model field"]
```

- **Database theo tenant**: `fx_t_<tenant uuid hex>` (`FACTORIX_TDENGINE_DB_PREFIX`, ADR-002). Mọi đối tượng vật lý do FactoriX tạo được đăng ký trong PostgreSQL (`storage_objects`, `storage_physical_registry`, ADR-012) để reset/xóa chỉ chạm đúng đối tượng của tenant.
- **Operational history** (ADR-003): ghi tự động mọi quan sát khi `FACTORIX_RECORD_OPERATIONAL=true` (compose đặt `true`); phục vụ sparkline 15 phút, `value_at()`, Historian chế độ `operational` (UI: **Raw**). Giữ `FACTORIX_OPERATIONAL_HISTORY_DAYS` (mặc định 7) ngày.
- **Storage objects** (ADR-009, ADR-016): người dùng tạo Database → Supertable → Subtable qua wizard; subtable được bind tới tín hiệu hoặc trường Data Model (`storage_bindings`, `row_assembly_policy`).

### 6.2 Chế độ ghi (recording modes)

| Chế độ | Ý nghĩa | Nơi áp dụng |
|---|---|---|
| `ON_CHANGE` | Baseline ở mẫu/epoch/revision đầu tiên; luôn ghi khi chất lượng hoặc lý do thay đổi; so sánh canonical (bool/int64/float64 hữu hạn với `-0.0 == 0.0`/chuỗi NFKC/enum/json sắp khóa/timestamp UTC); deadband số học `absolute` hoặc `percent` neo vào giá trị **đã ghi** cuối; tùy chọn `maxCheckpointInterval` để giữ nhịp (`record_kind='checkpoint'`) | Tín hiệu (`modules/recording_policy.py`), trường model (`storage_model_recorder.py`) |
| `EVERY_ACQUISITION` | Ghi mọi `event_uid` / mọi mẫu model | Tín hiệu, trường model |
| `INTERVAL` | Một điểm cho mỗi bucket UTC `[k*I, (k+1)*I)`, backfill trong `lateTolerance`, ghi chuyển chất lượng trong bucket; bucket rỗng materialize theo `missingPolicy` = `GAP_MARKER` / `NULL` / `HOLD_LAST_WITH_QUALITY` (không bịa giá trị GOOD) | Tín hiệu |
| `ON_NEW_EVENT` | Một hàng chứa mọi trường bound khi định danh sự kiện thay đổi (row assembly `ATOMIC_EVENT`) | Trường model |

### 6.3 Ghi trường Data Model: record outbox → recorder

```mermaid
sequenceDiagram
    participant ENG as Model engine
    participant PG as PostgreSQL
    participant DISP as RecordingDispatcher
    participant TD as TDengine
    ENG->>PG: một transaction: upsert model_state + so với storage_field_state
    ENG->>PG: nếu cần ghi: INSERT storage_record_outbox (PENDING) + cập nhật state
    DISP->>PG: claim lô PENDING (có lease)
    DISP->>TD: INSERT vào subtable đích
    alt TDengine chấp nhận
        DISP->>PG: status CONFIRMED
    else lỗi
        DISP->>PG: retry với backoff, FAILED khi hết ngân sách (hiện trên Storage UI)
    end
```

Lô bị claim mà dispatcher chết giữa chừng sẽ được phát lại sau lease; khóa `(ts, event_key)` làm việc ghi idempotent.

### 6.4 Vòng đời đối tượng & saga publish

```mermaid
stateDiagram-v2
    [*] --> DRAFT: tạo bản nháp (storage_object_drafts)
    DRAFT --> DRAFT: sửa, validate, plan, simulate
    DRAFT --> CANCELLED: xóa bản nháp
    DRAFT --> PREPARING: publish (storage_operations)
    PREPARING --> APPLYING: chạy DDL
    APPLYING --> VERIFYING: đọc lại SHOW / INFORMATION_SCHEMA
    VERIFYING --> APPLIED: khớp, đăng ký storage_objects
    PREPARING --> FAILED
    APPLYING --> FAILED
    VERIFYING --> FAILED
    APPLIED --> ACTIVE: đối tượng đang ghi
    ACTIVE --> PAUSED: pause
    PAUSED --> ACTIVE: resume
    ACTIVE --> RETIRED: retire
    PAUSED --> RETIRED: retire
    RETIRED --> PURGED: DELETE + confirm_name
    ACTIVE --> PURGED: DELETE + confirm_name
```

- `APPLIED` chỉ được đặt sau khi đọc lại TDengine xác nhận DDL (`modules/storage_revisions.py`).
- Endpoint: `POST /api/v1/storage/td/objects/drafts` → `.../drafts/{id}/validate` · `/plan` · `/simulate` · `/publish` (**202 Accepted**, saga chạy nền); `POST /api/v1/storage/td/objects/{id}/pause|resume|retire`; `DELETE /api/v1/storage/td/objects/{id}?confirm_name=<tên>` (supertable còn subtable hoạt động → 409 `DEPENDENCY_EXISTS` trừ khi `force=true`).
- **Historian**: `POST /api/v1/historian/query` (≤ 20 series, ≤ 5000 điểm, ≤ 366 ngày; trả kèm fidelity và ghi chú coverage), `/historian/latest`, `/historian/events`, `/historian/views`, export CSV (`export_jobs`, chống formula injection, file hết hạn trả 410 `EXPORT_EXPIRED`).
- **PostgreSQL Explorer** (tab trong Storage Management): xem schema/quan hệ/dữ liệu control plane ở chế độ chỉ đọc (xem mục 9).

---

## 7. Dashboard Studio

Dashboard là **view chỉ đọc** do người dùng tự dựng (ADR-019; hợp đồng dashboard ở docs/README.md Phần III). Backend chỉ lưu metadata và phân giải nguồn; trình duyệt tự lấy dữ liệu qua Historian và `/stream`. Không có nguồn URL/SQL/script, không có lệnh ghi xuống thiết bị.

### 7.1 Tài liệu (document schema v1 & v2)
- **`schema_version`**: registry hỗ trợ **1 và 2** (`SUPPORTED_SCHEMA_VERSIONS = (1, 2)`). v2 thêm `objects` (tối đa 200 đối tượng canvas) và `settings.layout_mode` = `grid` | `canvas` (kèm `settings.canvas`); v2 cho phép document tới 2 MB (v1: 1,5 MB).
- `settings`: `theme` (preset `factorix_light` / `control_room_dark` / `industrial_neutral` + ghi đè accent, canvas, surface, text, radius, gap, font_scale), `time_range` (tương đối `5m`…`30d` hoặc tuyệt đối), `refresh` (`live`, `10s`, `30s`, `1m`, `5m`, `off`), `row_height`.
- `variables` (≤ 10): bộ chọn tài nguyên (`type: resource`, lọc theo `resource_type`).
- `widgets` (≤ 40): `id`, `type`, `title`, `layout` theo breakpoint `lg` 12 cột / `md` 6 / `sm` 1, `hidden`, `time` (theo dashboard hoặc riêng), `bindings`, `options` (chỉ các khóa registry khai báo; khóa lạ bị từ chối).
- **Binding source** — đúng 3 loại trong dashboard của người dùng: `signal` (`signal_id`), `model_field` (`model_id` + `field_path` chính xác), `signal_key` (tín hiệu ACTIVE có `key` đó trên tài nguyên đang chọn trong biến; khớp chính xác theo `(resource_id, key)`). Riêng **tài liệu template** dùng thêm `{"kind": "role", "role": "<role id>"}` và được ánh xạ sang nguồn thật khi tạo dashboard. Hiển thị: `label`, `color`, `unit`, `scale`, `offset`.

### 7.2 Widget registry
`apps/center/src/factorix/application/dashboards/registry.py` là nguồn sự thật duy nhất: **50 widget trong 8 nhóm**. API validate `options` theo registry, Studio dựng inspector từ `GET /api/v1/dashboards/widget-types`. Giới hạn tài liệu: 40 widget, 200 đối tượng canvas, 400 binding, 400 tham chiếu `/resolve`, cửa sổ ≤ 366 ngày.

| Nhóm (`category`) | Widget (`type`) |
|---|---|
| `value` (6) | Value (`kpi`), Gauge (`gauge`), Progress (`progress`), Bullet indicator (`bullet`), Range & deviation (`range_indicator`), Value grid (`value_grid`) |
| `status` (2) | Status (`status`), Alarm summary (`alarm_summary`) |
| `trend` (6) | Time series (`timeseries`, ≤ 20 series), State timeline (`state_timeline`), Sparkline matrix (`sparkline_matrix`), Status history (`status_history`), Interval Gantt (`gantt`), Deviation chart (`deviation_chart`) |
| `compare` (9) | Bar chart (`bar`), Pie chart (`pie`), Matrix heatmap (`heatmap_matrix`), Pareto chart (`pareto`), Waterfall bridge (`waterfall`), Radar profile (`radar`), Parallel coordinates (`parallel`), Treemap hierarchy (`treemap`), Sankey flow (`sankey`) |
| `distribution` (11) | Histogram (`histogram`), XY scatter (`scatter`), Time distribution (`heatmap_distribution`), Calendar heatmap (`calendar_heatmap`), Box plot (`boxplot`), OHLC range (`ohlc`), Polar distribution (`wind_rose`), Operating envelope (`operating_envelope`), SPC control chart (`spc`), Frequency spectrum (`frequency_spectrum`), Capability distribution (`capability_distribution`) |
| `table` (6) | Latest values (`latest_table`, ≤ 50 nguồn), History table (`history_table`, ≤ 10 series), Asset comparison (`asset_comparison`), Summary statistics (`summary_table`), Pivot table (`pivot_table`), Event & quality log (`event_log`) |
| `industrial` (5) | Equipment (`equipment`), Dynamic collection (`collection`), Node topology (`node_graph`), Spatial overlay (`spatial_heatmap`), Offline geomap (`geomap`) |
| `content` (5) | Text (`text`, Markdown giới hạn), Image (`image`, ảnh raster nhúng ≤ 400 000 ký tự), Divider (`divider`), Link (`link`), Dashboard list (`dashboard_list`) |

### 7.3 Vòng đời
- Mọi thay đổi dùng khóa lạc quan theo `version` (lệch → 409 `RESOURCE_VERSION_CONFLICT`).
- **Validate** hai mức: cấu trúc (mọi lần ghi, 422 `VALIDATION`) và đầy đủ khi **Publish** (mọi binding phải phân giải được và phù hợp widget, 422 `PUBLISH_BLOCKED`).
- **Publish** tạo revision bất biến (`dashboard_revisions.document_json`); **Restore** chép một revision vào bản nháp; **Duplicate**; **Archive/Unarchive**; **Delete** chỉ cho dashboard đã archive (xóa luôn revision, 409 `NOT_ARCHIVED` nếu chưa).
- **Export** `{format: "factorix.dashboard", format_version: 1, ...}` và **Import** (binding không phân giải được trong tenant được giữ lại, báo cảnh báo và chặn publish).
- **Templates**: backend có **8 template dựng sẵn** theo *role* — `machine_overview`, `process_trends`, `line_status_board`, `energy_monitoring`, `multi_asset_comparison`, `historical_analysis`, `distribution_quality`, `process_mimic_canvas` (`application/dashboards/templates.py`); template không chứa định danh/tín hiệu thật, người dùng ánh xạ role → nguồn. Hộp thoại **New dashboard** chỉ gọi `listTemplates({include_builtin: false})` nên chỉ hiển thị **hai điểm bắt đầu trống** ("Blank grid dashboard", "Blank Process Canvas (v2)") và template do tenant lưu từ dashboard; 8 template built-in hiện dùng qua API/backend. Dashboard đã archive mới xóa được; xóa dashboard đang hoạt động trả 409 `NOT_ARCHIVED` trừ khi `?force=true`.

### 7.4 Mở một dashboard

```mermaid
sequenceDiagram
    participant U as Người dùng
    participant WEB as Dashboard runtime (browser)
    participant API as /api/v1/dashboards
    participant H as /api/v1/historian/query
    participant WS as WS /stream
    U->>WEB: mở /dashboards/:id
    WEB->>API: GET /{id}/published
    API-->>WEB: document (revision đã publish)
    WEB->>API: POST /resolve (mọi binding, ≤ 400 ref, theo giá trị biến)
    API-->>WEB: token Historian + capabilities (latest, live, historical, fidelity)
    WEB->>WS: subscribe signal ids (socket dùng chung, đếm số subscriber)
    WS-->>WEB: snapshot + frame latest
    WEB->>API: GET /api/v1/data-models/{id}/latest (trường model)
    WEB->>WS: subscribe_models
    WEB->>H: POST query, nhóm theo cửa sổ thời gian, ≤ 20 token / request
    H-->>WEB: series + fidelity
    loop theo settings.refresh (≥ 10 s)
        WEB->>H: truy vấn lại lịch sử
    end
```

Socket `/stream` mở khi subscriber đầu tiên đăng ký và đóng khi subscriber cuối rời đi, tự kết nối lại và gửi lại subscription (`apps/web/src/lib/liveStream.ts`). Request Historian giống nhau được dùng chung, request lỗi thời bị hủy; với `live_append`, frame live mới hơn điểm cuối được nối vào series. Chất lượng/độ tươi luôn là phán quyết của server; thiếu chất lượng hiển thị "unknown", không bao giờ hiển thị GOOD.

---

## 8. Chất lượng & độ tươi dữ liệu

Nguồn quy tắc: `domain/signal_state.py`, `application/live/freshness_service.py` (một bộ đánh giá duy nhất cho mọi bề mặt live), hợp đồng freshness ở docs/README.md Phần III.

| Khái niệm | Giá trị | Nguồn |
|---|---|---|
| Source quality (`quality` / `raw_quality`) | `GOOD`, `UNCERTAIN`, `BAD` | Do acquisition đọc/giải mã; lưu trong `latest_signal_state.quality` |
| Freshness | `FRESH`, `DELAYED`, `STALE`, `UNKNOWN`, `NO_DATA` | Tính khi phục vụ, từ tuổi `last_acquired_at` + bằng chứng pipeline |
| Effective status (badge trên UI) | `GOOD`, `UNCERTAIN`, `BAD`, `STALE`, `NO_DATA`, `DISABLED`, `PAUSED` | Kết hợp hai trục trên |

Ngưỡng: `stale_after_ms = max(2 × interval_ms, 12 000)`, với `interval_ms` = `signal_definitions.expected_interval_ms` → `acquisition_jobs.interval_ms` → 1000.

```mermaid
flowchart TD
    S{"binding tắt / tài nguyên archived?"} -->|có| DIS["DISABLED"]
    S -->|không| P{"connection paused?"}
    P -->|có| PA["PAUSED (giữ giá trị cuối)"]
    P -->|không| N{"có quan sát?"}
    N -->|không| ND["NO_DATA"]
    N -->|có| Q{"source quality"}
    Q -->|BAD hoặc null không cho phép| BAD["BAD"]
    Q -->|UNCERTAIN| UN["UNCERTAIN"]
    Q -->|GOOD| F{"freshness verdict"}
    F -->|STALE| ST["STALE (giữ giá trị cuối)"]
    F -->|DELAYED| GD["GOOD + DELAYED (đang truyền)"]
    F -->|FRESH| G["GOOD"]
```

- **DELAYED** nghĩa là giá trị vẫn đang được tạo ở nguồn nhưng đến trễ (ví dụ đang replay); **STALE** nghĩa là nguồn im lặng (có dữ liệu mới hơn của cùng connection mà tín hiệu này không có, hoặc không có lần đọc thành công nào trong ngưỡng), hoặc trễ quá `max(10 × stale_after, 300 s)`.
- UI chỉ hiển thị phán quyết của server: badge effective status ở Signals/Overview/Dashboard, "Data delayed" trên Overview, đếm "N delayed" trong tóm tắt tín hiệu. STALE/PAUSED/DELAYED giữ giá trị cuối; chỉ BAD/NO_DATA/DISABLED hiển thị "—".
- **Sức khỏe kết nối** lưu: `HEALTHY` / `DEGRADED` / `UNKNOWN`; hiệu dụng thêm `PAUSED`, `ARCHIVED`, `IDLE` (không có binding hoạt động). Connection có binding nhưng không có mẫu mới trong `max(3 × interval, 30 s)` → `DEGRADED` "No samples received for N s."

---

## 9. Bảo mật

- **Khởi tạo lần đầu**: khi chưa có quản trị viên (`setup_required: true` trong `GET /api/v1/auth/status`), `/` chuyển tới **Setup** (`/setup`). Wizard chọn **vai cố định** `EDGE` hoặc `CENTER`, tên hiển thị, timezone, `advertised_endpoint` (CENTER, dạng `https://host[:port]`) rồi tài khoản admin; `POST /api/v1/installation/setup` (201) tạo **nguyên tử** installation profile + admin + TLS identity. Nếu đặt `FACTORIX_BOOTSTRAP_TOKEN`, request phải gửi header `X-Bootstrap-Token` (so sánh hằng thời gian; sai → 403 `BOOTSTRAP_DENIED`); không đặt token thì chỉ mở ở `development`, còn `production` trả 403 `BOOTSTRAP_DISABLED`. Legacy `POST /api/v1/auth/bootstrap` vẫn tồn tại cho tương thích (tạo profile EDGE mặc định) và trả 409 `ADMIN_EXISTS` khi đã có admin.
- **Vai trò**: Administrator, Engineer, Operator, Viewer và Auditor có quyền riêng theo route. Administration → Users & Roles cho phép quản trị viên tạo tài khoản, đổi vai trò, vô hiệu hóa và đặt lại mật khẩu. Hệ thống thu hồi phiên khi đổi vai trò, khóa hoặc đổi mật khẩu. Yêu cầu khóa hay hạ vai trò Administrator cuối cùng bị từ chối với `LAST_ADMIN` và được ghi audit. Khóa tích hợp chỉ dùng cho API công khai trong phạm vi cấp riêng.
- **Mật khẩu**: 12–128 ký tự, ≥ 3 nhóm ký tự, chặn mật khẩu dễ đoán (`domain/passwords.py`); băm Argon2 (`platform/security.py`). Đăng nhập sai 5 lần → khóa 15 phút. Đặt lại mật khẩu qua mã email (hiệu lực 10 phút, cần `FACTORIX_SMTP_*`).
- **Phiên & CSRF**: cookie `fx_session` (HttpOnly, SameSite=Lax, `Secure` theo `FACTORIX_COOKIE_SECURE`), thời hạn `FACTORIX_SESSION_TTL_MINUTES` (mặc định 480 phút); cookie `fx_csrf` + header `X-CSRF-Token` bắt buộc cho request thay đổi dữ liệu. CORS chỉ cho `FACTORIX_WEB_ORIGIN`; response có Content-Security-Policy. `/stream` kiểm tra cookie phiên và origin cùng nguồn.
- **Bí mật kết nối OT**: lưu trong `secret_store`, mã hóa Fernet bằng `FACTORIX_DATA_KEY` (mất khóa = mất mọi bí mật đã mã hóa); API chỉ trả `secret_configured`, cấu hình trả về đã che. Acquisition giải mã trong tiến trình; snapshot LKG đã bỏ secret; `provenance` của quan sát không chứa thông tin đăng nhập.
- **PostgreSQL Explorer**: chỉ admin; mỗi request chạy trong transaction `SET TRANSACTION READ ONLY` + `SET LOCAL ROLE factorix_explorer_ro` (PostgreSQL tự từ chối mọi ghi/DDL), có `statement_timeout` (preview 5 s, đếm chính xác 10 s); các bảng nhạy cảm (`alembic_version`, `admin_accounts`, `secret_store`, `sessions`, `password_reset_codes`, `login_throttle`, `audit_events`, `peer_trust`, `pairing_sessions`) bị ẩn và trả 403 `ACCESS_DENIED`; giá trị cột/khóa JSON nhạy cảm được che `********`; dữ liệu lọc theo tenant (`modules/postgres_explorer.py`).
- **Thao tác phá hủy**: `revert-to-zero` cũ bị vô hiệu vĩnh viễn (410); Clear Telemetry yêu cầu cụm từ `CLEAR TELEMETRY` + mật khẩu admin và giữ nguyên cấu hình (ADR-007). Test phá hủy bị chặn ngoài DB test (`tests/safety/test_destructive_guard.py`).
- **Mạng**: DB/broker/TSDB chỉ bind `127.0.0.1`; mọi endpoint OT được cấu hình tự động nằm trong allowlist, thêm ngoại lệ bằng `FACTORIX_OT_ALLOWLIST`.
- **Bí mật cấu hình**: chỉ trong `.env` (mẫu `.env.example`), không bao giờ commit; entrypoint không in DSN chứa mật khẩu.

---

## 10. Vận hành (Runbook)

### 10.1 Triển khai & tài khoản quản trị đầu tiên
1. Sao chép `.env.example` thành `.env`, thay mọi giá trị `change-me...` / `example...` bằng bí mật riêng của nhà máy (mật khẩu PostgreSQL, RabbitMQ, TDengine DSN, `FACTORIX_DATA_KEY` — khóa Fernet, `FACTORIX_BOOTSTRAP_TOKEN`). Không commit `.env`.
   - **Docker Compose (mặc định trong `.env.example`)**: giữ nguyên hostname service (`factorix-postgres`, `factorix-rabbitmq`, `factorix-tdengine`) và khai báo bắt buộc `FACTORIX_TDENGINE_DSN` với mật khẩu khớp instance TDengine (không dùng mật khẩu mặc định ở production).
   - **Host-native (chạy trực tiếp trên máy phát triển ngoài Docker)**: thay các hostname trên thành `127.0.0.1`.
   - `FACTORIX_ENVIRONMENT` chỉ chấp nhận `development`, `test`, hoặc `production` (mặc định `production`).
2. Chạy `./run-appliance.ps1` (hoặc `docker compose up -d --build`). Script kiểm tra mã thoát build/up, đối chiếu image container đang chạy, bắt buộc `/health/ready` trả HTTP 200 với `status = "ready"`, rồi in Git SHA, revision Alembic và kết quả `GET /api/v1/auth/status` (`admin_exists`, `bootstrap_enabled`, `setup_code_required`).
3. Mở `http://127.0.0.1:8080` → tự chuyển `/setup`: chọn **Edge** hoặc **Center** (vai cố định), nhập **Setup code** nếu `setup_code_required`, rồi tạo quản trị viên (mục 9). Sau khi xong, `setup_required`/`bootstrap_enabled` trả `false`; yêu cầu tạo quản trị viên thứ hai bị từ chối với `409 ADMIN_EXISTS`.
4. Nâng cấp: sao lưu trước (10.3), cập nhật mã, chạy `./run-appliance.ps1`; container appliance tự chạy `alembic upgrade head` khi khởi động.

Xem thêm hướng dẫn vận hành trực ca ở `docs/README.md` Phần IV (*Shift operations runbook*).

### 10.2 Sức khỏe, log & kiểm tra nhanh
```powershell
docker compose ps
docker logs -f --tail 100 factorix-appliance
Invoke-RestMethod http://127.0.0.1:8080/health/live
Invoke-RestMethod http://127.0.0.1:8080/health/ready

# Chất lượng tín hiệu (bảng chỉ lưu GOOD / UNCERTAIN / BAD; STALE được tính khi phục vụ)
docker exec factorix-postgres psql -U factorix -d factorix -c "SELECT quality, count(*) FROM latest_signal_state GROUP BY quality;"

# Kết nối OT và heartbeat của acquisition / ingestion
docker exec factorix-postgres psql -U factorix -d factorix -c "SELECT name, protocol, status, health, last_error FROM connections WHERE status <> 'ARCHIVED';"
docker exec factorix-postgres psql -U factorix -d factorix -c "SELECT instance_id, role, health, broker_ok, spool_pending, fast_buffered, last_heartbeat FROM collector_runtime_status;"

# RabbitMQ: ping và độ sâu hàng đợi
docker exec factorix-rabbitmq su-exec rabbitmq rabbitmq-diagnostics -q ping
docker exec factorix-rabbitmq su-exec rabbitmq rabbitmqctl list_queues name type messages messages_ready messages_unacknowledged

# TDengine: ping taosAdapter, liệt kê database (-p hỏi mật khẩu root đã cấu hình)
docker exec factorix-tdengine curl -fsS http://127.0.0.1:6041/-/ping
docker exec -it factorix-tdengine taos -p -s "SHOW DATABASES;"
```
Lệnh `psql` giả định `POSTGRES_USER` / `POSTGRES_DB` mặc định `factorix`. Trên UI, Overview hiển thị `collector_status` / `data_collection_status`. `GET /api/v1/edges` trả **runtime collector cục bộ** (đọc `collector_runtime_status` với `role='acquisition'`): `health`/`effective_health` ∈ `NOT_ENROLLED` / `OFFLINE` / `DEGRADED` / `ONLINE`, `delivery_lag_ms`, độ sâu broker. Danh sách Edge từ xa của fleet là `GET /api/v1/fleet/edges`; `POST /api/v1/edges` (fleet/release cũ) đã ngừng và trả `410 LEGACY_EDGE_RETIRED`.

### 10.3 Sao lưu & khôi phục
- PostgreSQL: `pg_dump -Fc` trong container `factorix-postgres`, khôi phục thử vào container tạm — chi tiết: `docs/README.md` Phần IV (*Backup, Verification, Restore & Migration Rollback*).
- TDengine: `taosdump` từng database tenant; RabbitMQ chỉ là truyền tải (export definitions nếu cần).
- Luôn sao lưu PostgreSQL và TDengine trước khi nâng cấp hoặc chạy Clear Telemetry (`docs/README.md` Phần IV, *Storage reset & preservation*).

### 10.4 Sự cố thường gặp

```mermaid
flowchart TD
    A["Triệu chứng trên UI"] --> B{"Overview / Signals<br/>báo gì?"}
    B -->|"Data delayed / DELAYED sau khi khởi động lại"| R1["Replay đang xả spool<br/>→ chờ, theo dõi spool_pending giảm"]
    B -->|"STALE / connection DEGRADED"| R2["Nguồn OT im lặng<br/>→ kiểm tra connections.last_error, commissioning"]
    B -->|"Collector OFFLINE"| R3["Acquisition không heartbeat<br/>→ log appliance, collector_runtime_status"]
    B -->|"Không có lịch sử / Historian rỗng"| R4["TDengine lỗi ghi<br/>→ log ingestion, queue ingest.q tăng"]
    B -->|"Thiếu một phần dữ liệu"| R5["Kiểm tra factorix.telemetry.dlq"]
```

| Sự cố | Dấu hiệu | Nguyên nhân thường gặp | Cách xử lý |
|---|---|---|---|
| **Dữ liệu live trễ sau khi khởi động lại** | Overview "Data delayed", tín hiệu `DELAYED`, `spool_pending > 0` | Spool đang replay backlog tích lũy khi RabbitMQ gián đoạn; replay nhường lane live nhưng vẫn chiếm công suất Center | Chờ `spool_pending` về 0; kiểm tra `messages_ready` của `ingest.q`/`live.q` không tăng mãi; giữ prefetch mặc định 8/32 (prefetch lớn làm bộ điều tốc replay "mù", CT-21) |
| **DLQ có message** | `factorix.telemetry.dlq` > 0 | Envelope bị từ chối lặp lại quá `x-delivery-limit` (5) — dữ liệu hỏng, lỗi ghi không retry được | Xem log `factorix.ingestion` quanh thời điểm đó và bảng `observation_quarantine`; sửa nguyên nhân trước khi xử lý message trong DLQ qua management UI (`127.0.0.1:15672`) |
| **TDengine lỗi ghi** | `ingest.q`/`live.q` tăng, `storage_health` xấu, Historian không có điểm mới | `factorix-tdengine` dừng/đầy đĩa, DSN sai | `docker compose ps`, ping taosAdapter, `docker logs factorix-tdengine`; message ở lại RabbitMQ (ACK chỉ sau commit) và được xử lý tiếp khi TDengine hồi phục |
| **Collector không báo cáo** | `collector_status` `OFFLINE`, `last_heartbeat` cũ | Tiến trình acquisition crash-loop (xem "exited with code … restarting" trong log), thiếu `FACTORIX_RABBITMQ_URL`/`FACTORIX_TDENGINE_DSN`, sai `FACTORIX_DATA_KEY` | `docker logs factorix-appliance`; kiểm tra `.env`; entrypoint tự khởi động lại tiến trình với backoff tối đa 30 s |
| **Connection DEGRADED** | `health = DEGRADED`, "No samples received for N s." | Thiết bị/mạng OT, timeout, cấu hình địa chỉ | Chạy commissioning trên trang Connections; xem `last_error` |
| **Ghi trường model thất bại** | Storage UI hiển thị hàng `FAILED` | Subtable/cột không khớp, TDengine lỗi | Xem `storage_record_outbox` (`status`, `last_error`), sửa binding rồi thử lại |

---

## 11. Phát triển

### 11.1 Bố cục repository
```
.
├── apps/                          # 4 package, 1 image; chi tiết: apps/README.md
│   ├── center/                    # `factorix-center`: FastAPI, asyncpg, aio-pika, taos-ws-py
│   │   ├── src/factorix/
│   │   │   ├── application/       # bounded context: collector, dashboards, fleet, health, history,
│   │   │   │                      #   ingestion, installation, live, replication, reset
│   │   │   ├── domain/            # logic thuần: canonical, quality, signal_state, rules, formula, units, uns
│   │   │   ├── modules/           # 31 module: data_models, storage_revisions/bindings, historian_*, ...
│   │   │   ├── platform/          # settings, db, broker, tdengine, security, pg_explorer_role, after_commit
│   │   │   ├── transport/         # FastAPI app, http routers, ws hub/stream, background workers, phục vụ SPA
│   │   │   ├── adapters/          # legacy_pg_telemetry (đường ghi PostgreSQL cũ, chỉ còn để tương thích)
│   │   │   └── ingestion/         # worker RabbitMQ -> epoch fence -> TDengine -> NOTIFY
│   │   ├── migrations/versions/   # Alembic 0001 -> 0040 (head: 0040_output_policy)
│   │   └── tests/                 # unit/, contracts/, integration/
│   ├── acquisition/               # `factorix_acquisition`: connectors/, jobs, mapping, config_provider,
│   │                              #   pg_control, publisher, spool, replay, runtime; tests unit/ + integration/
│   ├── shared/src/factorix_core/  # contracts (notify, runtime_status), đặt tên/SQL TDengine, time
│   └── web/                       # Web Console: React 18, TypeScript, Vite 5, Tailwind, ECharts
├── docs/README.md                 # tài liệu kỹ thuật duy nhất: kiến trúc, ADR, hợp đồng, vận hành, storage, test
├── wiki/README.md                 # hướng dẫn sử dụng theo màn hình (+ wiki/images/)
├── harness/                       # khung làm việc cho kỹ sư/agent: START_HERE.md, knowledge/, rules/, công cụ
├── AGENTS.md                      # điểm vào cho agent, trỏ tới harness/START_HERE.md
├── infrastructure/README.md       # entrypoint, bootstrap, backup, schema PostgreSQL khởi tạo
├── tests/README.md                # simulator 5 giao thức, benchmark, guard an toàn
├── .github/workflows/ci.yml       # CI: ứng dụng, migration, Harness, release và launcher
├── Dockerfile · .dockerignore · docker-compose.yml · docker-compose.test.yml · run-appliance.ps1
├── .env.example · .env.test.example · pytest.ini · conftest.py · .gitignore · .gitattributes
└── README.md                      # tài liệu này
```

### 11.2 Chạy test (giống CI)
```powershell
# python-unit: unit, safety, contract & simulator (không cần DB thật).
# Đặt FACTORIX_ENVIRONMENT=test, FACTORIX_DATABASE_URL (driver postgresql+asyncpg, DB tên *_test)
# và FACTORIX_DATA_KEY (khóa Fernet dùng riêng cho test) như trong .github/workflows/ci.yml.
$env:PYTHONPATH = ".;apps/center/src;apps/acquisition/src;apps/shared/src"
python -m pytest apps/center/tests/unit apps/center/tests/contracts apps/acquisition/tests/unit tests/safety tests/simulators -q

# web-build
Push-Location apps/web; npm ci; npm run check; npm run build; npm test; Pop-Location

# storage-integration: PostgreSQL 17 + RabbitMQ 4.4 + TDengine 3.4.3.9 riêng cho test
# (docker compose -f docker-compose.test.yml up -d, xem docs/README.md Phần VI),
# FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB và các biến kết nối như ci.yml.
Push-Location apps/center; python -m alembic upgrade head; Pop-Location
python -m pytest apps/center/tests/integration apps/acquisition/tests/integration -v --tb=short
```
- `pytest.ini` (cấu hình pytest duy nhất ở root) mặc định chạy `apps/center/tests/unit`, `apps/center/tests/contracts`, `apps/acquisition/tests/unit`; test trong `*/tests/integration` mang marker `integration`.
- Đo chi phí pipeline trong tiến trình (không cần broker/DB): `python tests/load/bench_pipeline.py --signals 336 --cycles 30 --repeat 3`.
- Giả lập 5 giao thức OT: `python -m tests.simulators` (profile `sim` trong `docker-compose.test.yml`).
- **Không chạy bộ integration tự động vào stack đang vận hành.** Đây là quy tắc của bộ test tự động, không phải lệnh cấm [nghiệm thu UI qua trình duyệt](harness/runbooks/feature-delivery.md#7-post-deploy-smoke-and-owner-selected-browser-acceptance) ở bản deploy được chỉ định để thử.

### 11.3 CI (`.github/workflows/ci.yml`)

```mermaid
flowchart LR
    PUSH["push / pull_request"] --> U["python-unit<br/>kiểm tra đúng 1 Alembic head<br/>pytest unit + contracts + acq-unit + safety + simulators"]
    PUSH --> W["web-build<br/>npm ci · npm run check · npm run build"]
    U --> I["storage-integration<br/>postgres:17-alpine + rabbitmq:4.4 + tdengine 3.4.3.9<br/>upgrade head → downgrade 0012_outbox_confirmed_index → upgrade head<br/>pytest integration"]
```

- `python-unit` chạy trên Python 3.12, cài `infrastructure/docker/requirements.txt`, xác minh `alembic heads` chỉ có **một** head trước khi chạy test.
- `web-build` dùng Node 22, kiểm dependency, kiểu dữ liệu, build và test. `release-and-harness` chạy kiểm tra đóng gói, phân phối, installer và Harness. `bootstrap-rust` kiểm Rust theo lockfile. `installer-launchers` dựng hai launcher Linux và Windows từ cùng source. `windows-release-contracts` kiểm quyền tệp và hợp đồng kênh phát hành trên Windows.
- Các job Python cài thêm `infrastructure/docker/requirements-render.txt` với hash để dựng báo cáo. Bộ cài và ứng dụng dùng chung phiên bản package. Xem [runbook phát hành](harness/runbooks/installer-release.md) để đối chiếu commit, ZIP và bằng chứng theo nền tảng.
- `storage-integration` chỉ chạy sau `python-unit` (`needs`), dựng PostgreSQL/RabbitMQ/TDengine tạm, chạy **round-trip migration** (`upgrade head` → `downgrade 0012_outbox_confirmed_index` → `upgrade head`) rồi mới chạy `apps/center/tests/integration` + `apps/acquisition/tests/integration` với `FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB`.

### 11.4 Nhánh & migration
- Nhánh tích hợp là **`main`**. Thay đổi đi qua nhánh tính năng và pull request, chỉ merge khi CI xanh và chủ sở hữu chấp nhận (mục 14).
- **Một thay đổi schema = một migration Alembic**; repository luôn chỉ có **một Alembic head** (hiện tại `0040_output_policy`). Migration phải an toàn dữ liệu (chỉ thêm cột nullable/có default khi có thể), có `downgrade`, và được thử `downgrade` → `upgrade head` trước khi merge.
- Thay đổi hợp đồng giữa module (queue, NOTIFY, document dashboard, …) tuân theo ADR-018 (versioning) và cập nhật Phần III của `docs/README.md` trong cùng commit.

---

## 12. Dữ liệu vận hành thực tế (PC03)

Mục này mô tả cấu hình và dữ liệu đang chạy tại hiện trường do chủ dự án ghi nhận (2026-11-10/12); đây là dữ liệu runtime trong cơ sở dữ liệu, không phải giá trị mặc định của mã nguồn.

> Ví dụ lịch sử, không phải cấu hình hay bộ đếm hiện hành. Dùng endpoint đã được cấp quyền của hệ thống bạn.

### 12.1 Nguồn Dữ liệu Thực tế

Toàn bộ dữ liệu thực tế tại hiện trường đang được thu thập từ trạm thiết bị mô phỏng **PC03** tại địa chỉ IP nội bộ: **`<host-của-bạn>`**.

Hệ thống kết nối song song qua **5 giao thức công nghiệp**, tất cả đều đang ở trạng thái **`ACTIVE`** và sức khỏe **`HEALTHY`**:

| Tên Kết nối (Connection Name) | Giao thức | Địa chỉ Endpoint Nguồn | Chu kỳ / Cơ chế | Chức năng thu thập |
|---|---|---|---|---|
| **PC03 Modbus TCP 502** | `modbus_tcp` | `<host-của-bạn>:502` | Poll 1000 ms (Holding/Input Registers) | Tọa độ rung 3 trục, lưu lượng dòng chảy, mức dầu, điện áp/dòng điện pha |
| **PC03 OPC UA 4840** | `opcua` | `opc.tcp://<host-của-bạn>:4840/simulator/` | Monitored Items (Subscription) | Nhiệt độ máy (temp 1-7), nhiệt độ môi trường, áp suất 1 & 2 |
| **PC03 MQTT 1883** | `mqtt` | `mqtt://<host-của-bạn>:1883` | Sub topic `factory/+/+/telemetry` | Công suất tiêu thụ (P, Q, S), hệ số công suất PF, năng lượng tích lũy |
| **PC03 HTTP 443** | `http` | `http://<host-của-bạn>:443/` | Concurrent Poll 5000 ms (đối chiếu live PG ngày 2026-11-27) | Thông tin lệnh sản xuất (SO/WO), mã sản phẩm, số lượng Good/Bad, tiến độ |
| **PC03 WebSocket live** | `websocket` | `ws://<host-của-bạn>/ws/live` | Stream thời gian thực | Trạng thái máy (Run/Stop/Idle/Error), tốc độ vòng quay (Speed 1/2), ca làm việc, mã nhân viên |


### 12.2 Cây Phân cấp Tài sản

Hệ thống tài sản được tổ chức theo tiêu chuẩn phân cấp ISA-95:

```
[Enterprise] TIPA
 └── [Site] DongNai (code: DongNai)
      └── [Area] Factory-1
           └── [Zone] ASSY (Khu vực lắp ráp)
                ├── [Line] Assembly - AA10-01 (A1) ──> [Machine] AA10-01 (56 signals)
                ├── [Line] Assembly - AA10-02 (AB) ──> [Machine] AA10-02 (56 signals)
                ├── [Line] Assembly - AA10-03 (A3) ──> [Machine] AA10-03 (56 signals)
                ├── [Line] Assembly - AA10-04 (A4) ──> [Machine] AA10-04 (56 signals)
                ├── [Line] Assembly - AA10-05 (MM) ──> [Machine] AA10-05 (56 signals)
                └── [Line] Assembly - AA10-06 (A6) ──> [Machine] AA10-06 (56 signals)
```

- **Tổng số máy vận hành**: 6 máy (`AA10-01` đến `AA10-06`).
- **Tổng số tín hiệu đang hoạt động trên màn hình**: **336 tín hiệu** ($56 \times 6 = 336$).
- **Số tín hiệu trong Database**: **344 tín hiệu** (Gồm 336 tín hiệu `ACTIVE` + 8 tín hiệu `ARCHIVED` từ các máy thử nghiệm tạm thời trong các vòng review).

#### Nhóm 56 tín hiệu trên mỗi máy:
1. **Nhiệt độ & Môi trường**: `machine_temp_1` đến `machine_temp_7`, `ambient_temp`, `humidity`, `noise`.
2. **Cơ khí & Thủy lực**: `pressure_1`, `pressure_2`, `vibration_1_x/y/z`, `vibration_2_x/y/z`, `vibration_3_x/y/z`, `flow_rate_1`, `flow_rate_2`, `oil_level`.
3. **Năng lượng & Điện năng**: `voltage_1/2/3`, `current_1/2/3`, `power_active`, `power_reactive`, `power_apparent`, `power_factor`, `energy_active`, `energy_reactive`, `frequency`.
4. **Vận hành & Tốc độ**: `speed_1`, `speed_2`, `program_name`, `program_no`, `uptime_1`, `uptime_2`, `status`, `mode`, `stop_error`, `employee`.
5. **Sản xuất & Đơn hàng**: `so_id`, `wo_id`, `product_id`, `product_name`, `target_qty`, `good_qty`, `bad_qty`, `progress_percent`, `run_rate`.


### 12.3 Hệ thống 36 Data Models v2

Mỗi máy trong 6 máy sở hữu **6 Data Models** độc lập chạy ở chu kỳ mẫu 1.000 ms, tổng cộng là **36 Data Models** đang chạy (`ACTIVE`, `RUNNING`).

```
6 Máy (AA10-01 → AA10-06) × 6 Models/Máy = 36 Data Models v2
```

#### Chi tiết 6 loại Data Model:

##### 1. Model: `Condition` (Tình trạng kỹ thuật)
- **Mục đích**: Giám sát rung chấn 3 trục, nhiệt độ động cơ/bạc đạn, áp suất, lưu lượng và cảnh báo bất thường.
- **Số trường**: 30 trường leaf (đối chiếu live PG `output_groups.spec_json` ngày 2026-11-27).
- **Cấu trúc dữ liệu đầu ra JSON**:
```json
{
  "zone_name": "ASSY",
  "line_name": "Assembly - AA10-01 (A1)",
  "machine_name": "AA10-01",
  "source_timestamp": "2026-11-10T02:03:06.191Z",
  "publish_timestamp": "2026-11-10T02:03:22.289Z",
  "machine_temp_1": 64.2,
  "machine_temp_2": 65.1,
  "machine_temp_3": 63.8,
  "machine_temp_4": 66.0,
  "machine_temp_5": 62.4,
  "machine_temp_6": 61.9,
  "machine_temp_7": 64.7,
  "ambient_temp": 28.5,
  "pressure_1": 5.4,
  "pressure_2": 5.2,
  "humidity": 68.2,
  "noise": 74.1,
  "vibration_1_x": 0.12,
  "vibration_1_y": 0.15,
  "vibration_1_z": 0.08,
  "vibration_2_x": 0.11,
  "vibration_2_y": 0.14,
  "vibration_2_z": 0.09,
  "vibration_3_x": 0.13,
  "vibration_3_y": 0.16,
  "vibration_3_z": 0.10,
  "flow_rate_1": 18.4,
  "flow_rate_2": 17.9,
  "oil_level": 88.0,
  "status": 2
}
```

##### 2. Model: `Energy` (Tiêu thụ Năng lượng)
- **Mục đích**: Đo lường điện năng 3 pha, công suất tác dụng, công suất phản kháng và hệ số PF.
- **Số trường**: 18 trường.
- **Cấu trúc dữ liệu đầu ra JSON**:
```json
{
  "zone_name": "ASSY",
  "line_name": "Assembly - AA10-01 (A1)",
  "machine_name": "AA10-01",
  "source_timestamp": "2026-11-10T02:03:06.191Z",
  "publish_timestamp": "2026-11-10T02:03:22.289Z",
  "power_active": 42.6,
  "power_reactive": 12.3,
  "power_apparent": 44.3,
  "power_factor": 0.96,
  "voltage_1": 220.4,
  "voltage_2": 219.8,
  "voltage_3": 221.1,
  "current_1": 64.5,
  "current_2": 63.9,
  "current_3": 65.1,
  "energy_active": 15420.5,
  "energy_reactive": 3120.2,
  "frequency": 50.02
}
```

##### 3. Model: `State` (Trạng thái Máy)
- **Mục đích**: Ghi nhận máy đang Chạy (Run = 2), Dừng (Stop = 0), Nghỉ (Idle = 1), mã lỗi và người vận hành.
- **Số trường**: 9 trường.
- **Cấu trúc dữ liệu đầu ra JSON**:
```json
{
  "zone_name": "ASSY",
  "line_name": "Assembly - AA10-01 (A1)",
  "machine_name": "AA10-01",
  "source_timestamp": "2026-11-10T02:03:06.191Z",
  "publish_timestamp": "2026-11-10T02:03:22.289Z",
  "status": 2,
  "mode": 0,
  "stop_error": null,
  "employee": "21113185"
}
```

##### 4. Model: `Process` (Thông số Gia công & Chu kỳ)
- **Mục đích**: Tốc độ hoạt động, chương trình đang chạy và tổng thời gian chạy thực tế (uptime).
- **Số trường**: 13 trường.
- **Cấu trúc dữ liệu đầu ra JSON**:
```json
{
  "zone_name": "ASSY",
  "line_name": "Assembly - AA10-01 (A1)",
  "machine_name": "AA10-01",
  "source_timestamp": "2026-11-10T02:03:06.191Z",
  "publish_timestamp": "2026-11-10T02:03:22.289Z",
  "speed_1": 321.7,
  "speed_2": 295.3,
  "program_name": "ASM-STD-01",
  "program_no": "PRG-43203",
  "uptime_1": 4398,
  "uptime_2": 0,
  "status": 2,
  "employee": "21113185"
}
```

##### 5. Model: `Order` (Thông tin Đơn hàng)
- **Mục đích**: Theo dõi đơn hàng (Sales Order / Work Order), mục tiêu sản xuất và số lượng đạt/hỏng.
- **Số trường**: 13 trường.
- **Cấu trúc dữ liệu đầu ra JSON**:
```json
{
  "zone_name": "ASSY",
  "line_name": "Assembly - AA10-01 (A1)",
  "machine_name": "AA10-01",
  "source_timestamp": "2026-11-10T02:03:06.191Z",
  "publish_timestamp": "2026-11-10T02:03:22.289Z",
  "so_id": "SO-2026-0891",
  "wo_id": "WO-44102",
  "product_id": "PRD-GEAR-BOX-A",
  "product_name": "Hộp giảm tốc tiêu chuẩn A",
  "target_qty": 500,
  "good_qty": 412,
  "bad_qty": 4,
  "status": 2
}
```

##### 6. Model: `Order progress` (Tiến độ Đơn hàng)
- **Mục đích**: Tính toán tỷ lệ phần trăm hoàn thành và tốc độ sản xuất tức thời.
- **Giới hạn Release 1.0 (chủ đích):** 6 subtable `progress_line_aa10_01..06` (`st_production_order_progress`, gồm 24 binding `ATOMIC_EVENT` trên các trường `lot_serial`, `qty`, `so`, `wo`) hiện được giữ ở trạng thái **tắt (`PAUSED`)** vì nguồn mô phỏng `PC03` chưa phát sự kiện hoàn thành có UID/sequence đồng bộ nguyên tử. Tính năng ghi sự kiện hoàn thành tự động sẽ bật lại khi có nguồn completion event có UID/sequence ở giai đoạn sau.
- **Số trường**: 11 trường.
- **Cấu trúc dữ liệu đầu ra JSON**:
```json
{
  "zone_name": "ASSY",
  "line_name": "Assembly - AA10-01 (A1)",
  "machine_name": "AA10-01",
  "source_timestamp": "2026-11-10T02:03:06.191Z",
  "publish_timestamp": "2026-11-10T02:03:22.289Z",
  "so_id": "SO-2026-0891",
  "wo_id": "WO-44102",
  "progress_percent": 82.4,
  "run_rate": 45.2,
  "good_qty": 412,
  "bad_qty": 4
}
```

---

## 13. Thuật ngữ

| Thuật ngữ | Nghĩa trong FactoriX |
|---|---|
| **Appliance** | Một bản cài FactoriX tại nhà máy: Compose project `factoriX` với 4 container, hoặc 1 container dùng **PostgreSQL 17 nhúng** khi không có container `factorix-postgres` |
| **Vai installation (EDGE / CENTER)** | `installation_profile.role`, chọn một lần ở `/setup` và cố định: **EDGE** thu thập OT và ghép cặp với Center; **CENTER** tổng hợp nhiều Edge, quản fleet và **không thu thập OT cục bộ** |
| **Acquisition** | Bộ thu thập cục bộ `factorix_acquisition` (chỉ role EDGE) đọc thiết bị OT và publish lên RabbitMQ |
| **Center** | Package backend `apps/center` (`factorix-center`): API, Data Model engine, Historian — dùng cho **cả hai** vai; ingestion worker chỉ chạy ở role EDGE |
| **Connection** | Kết nối tới một nguồn OT (giao thức + endpoint + bí mật) |
| **Acquisition job** | Lịch đọc của một connection (poll/subscribe, `interval_ms`, timeout) |
| **Source field** | Một địa chỉ/đường dẫn đọc được trong job (register, node id, JSON path, …) |
| **Signal** | Một đại lượng gắn với tài nguyên (`signal_definitions`, có `key`, kiểu, đơn vị) |
| **Binding** | Liên kết source field → signal (`signal_bindings`) |
| **Observation** | Một mẫu giá trị của tín hiệu (`CanonicalObservation`: `event_uid`, `data_epoch`, `config_revision`, quality, thời gian) |
| **Envelope / batch** | Message RabbitMQ chứa nhiều observation (hợp đồng `obs-batch`, `docs/README.md` Phần III) |
| **Live lane / ingest lane** | Hàng đợi `factorix.telemetry.live.q` (dữ liệu mới) / `factorix.telemetry.ingest.q` (replay) |
| **DLQ** | `factorix.telemetry.dlq` — message bị từ chối quá số lần giao tối đa |
| **Spool** | SQLite cục bộ của acquisition, chỉ dùng khi RabbitMQ không truy cập được |
| **Replay** | Phát lại dữ liệu từ spool, tốc độ do `ReplayController` điều chỉnh |
| **Epoch (`data_epoch`)** | Thế hệ dữ liệu của tenant (`telemetry_generations.active_epoch`), tăng khi Clear Telemetry |
| **Config revision** | Số phiên bản cấu hình acquisition áp dụng, đóng dấu lên mỗi observation |
| **LKG** | Last Known Good — snapshot cấu hình cuối cùng hợp lệ, lưu file |
| **Latest state** | Giá trị mới nhất mỗi tín hiệu (`latest_signal_state`) |
| **Operational history** | Lịch sử đầy đủ tự động trong TDengine (`op_*` STables) |
| **Storage object** | Database / Supertable / Subtable TDengine do người dùng tạo và FactoriX quản lý |
| **Data Model (output group)** | Body JSON tổng hợp từ tín hiệu, lưu trong `output_groups` |
| **Mapping / calculated field** | Trường model lấy thẳng giá trị tín hiệu / tính bằng Custom Rule |
| **Freshness** | Độ tươi: `FRESH`, `DELAYED`, `STALE`, `UNKNOWN`, `NO_DATA` |
| **Effective status** | Trạng thái hiển thị tổng hợp quality + freshness |
| **Dashboard document** | JSON schema v1 hoặc v2 mô tả một dashboard (settings, variables, widgets; v2 thêm canvas objects) |
| **Historian token** | Định danh series do server cấp (`<signal uuid>` hoặc `mod:<model uuid>:<field path>`) |
| **Clear Telemetry** | Reset chọn lọc dữ liệu đo, giữ nguyên cấu hình (ADR-007) |

---

## 14. Nghiệm thu & phát hành

**Build bộ cài online-dependency:** trên checkout VPS sạch, dùng VS Code Remote-SSH → `Tasks: Run Task` → `FactoriX: Build Installer` ([cấu hình task](.vscode/tasks.json)), hoặc chạy `python3 -B -m tools.release build --ref HEAD --version <version> --platform linux/amd64 --package online` với version chưa dùng. Bộ cài này chỉ chứa image ứng dụng; PostgreSQL 17.11, RabbitMQ 4.4.0 và TDengine 3.4.3.9 chính thức được kéo theo digest đã ghim sau khi xác nhận kế hoạch, cần mạng lần đầu và không đóng gói lại image phụ thuộc. TDengine vẫn có thông báo quyền sử dụng riêng, không phải cấp phép tự động; lỗi sau khi đã tạo tài nguyên phải tiếp tục bằng đúng ZIP cũ. Bản online không OTA có thể rebuild cùng phiên bản bằng `--rebuild-from-sha256`, theo [điều kiện rebuild](harness/runbooks/installer-release.md#2-build-và-kiểm-tra). Xem [runbook phát hành](docs/README.md#developer-runbook--build-verify-list-cleanup) và [wiki cài đặt, Manager và build lại](wiki/README.md#9-cài-đặt-lần-đầu-bằng-bộ-cài-online).

Luồng mặc định FactoriX: xác định source → sửa ngay trên worktree `main` tại VPS → commit local → chạy test liên quan → nếu đổi ứng dụng, đưa đúng commit local lên bản thử `localhost:8080` → kiểm thử UI như người dùng thật → sửa và kiểm lại nếu fail → dọn đúng đồ thử và bàn giao. Không mặc định push, CI/CD, tạo nhánh/worktree, backup hay lab. Nếu chỉ Harness/docs, kiểm checkout, không restart ứng dụng. Chỉ đạo mới nhất của chủ dự án thay mặc định.

Xem [workflow](harness/rules/workflow.md), [kiểm thử](harness/runbooks/verification.md) và [đưa bản local lên 8080](harness/runbooks/feature-delivery.md). Bàn giao SHA, bản chạy đã kiểm, kết quả thật và những gì được giữ lại hoặc chưa kiểm. CI GitHub vẫn tồn tại cho những tác vụ được yêu cầu tích hợp từ xa; CI xanh không thay cho trải nghiệm UI.

---
*Tài liệu cập nhật ngày 2026-12-11: quy trình mặc định chuyển sang bàn giao local trên VPS, không đổi mã sản phẩm; trước đó cập nhật ngày 2026-12-03 theo `main` sau khi hợp nhất nhánh `edge` (mã không đổi so với `9aaadd2`); số liệu runtime ở mục 12 do chủ dự án ghi nhận trên hệ thống thật (2026-11-10/12).*
