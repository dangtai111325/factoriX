# `apps/` — ứng dụng và công cụ cài đặt FactoriX

Image ứng dụng gồm API, thu thập, thư viện chung và Web Console. Khi khởi động, `infrastructure/docker/entrypoint.sh` đọc vai trò trong `installation_profile.role` để chọn worker. Trình cài đặt và Update Agent chạy trên máy chủ. Dịch vụ dữ liệu chạy trong ba container riêng của bản cài online.

| Package | Tên phân phối | Vai trò | Ngôn ngữ / runtime |
|---|---|---|---|
| `apps/center` | `factorix-center` | API + WebSocket + ingestion + replication + dashboard + storage/historian | Python 3.12, FastAPI |
| `apps/acquisition` | `factorix-acquisition` | Thu thập OT đa giao thức, spool bền vững, publish telemetry | Python 3.12 |
| `apps/shared` | `factorix_core` (không đóng gói) | Hợp đồng dùng chung: NOTIFY, runtime status, đặt tên/SQL TDengine, thời gian | Python 3.12 |
| `apps/web` | `factorix-iiot-frontend` | Web Console (React 18 + TypeScript + Vite) | Node 22 build, tĩnh trong image |
| `apps/bootstrap` | `factorixctl` | Setup, Manager, Update Agent và kiểm tra gói | Rust, Linux và Windows x64 |

## `apps/center` — control plane, ingestion và read-side

Điểm vào: `factorix.main:app` → `factorix.transport.app:app` (FastAPI, phục vụ cả REST `/api/v1/*`, WebSocket
`/stream`, probe `/health/live` `/health/ready`, và SPA đã build).

Thư mục gốc của package (`src/factorix/`):

| Thư mục | Trách nhiệm |
|---|---|
| `domain/` | Mô hình thuần: `CanonicalObservation`, signal state, quality/freshness, epoch, quy ước UID |
| `application/` | Bounded context: `collector`, `dashboards`, `fleet`, `health`, `history`, `ingestion`, `installation`, `live`, `replication`, `reset` |
| `modules/` | Các mô-đun hạ tầng dùng chung: `data_models`, `storage_revisions`, `storage_bindings`, `historian_service`, `history_repository`, `live_state`, ... |
| `platform/` | Cổng ra ngoài: `broker.py` (RabbitMQ), `tdengine.py` (WebSocket SQL), PostgreSQL, settings |
| `ingestion/` và `application/ingestion/` | Điểm vào `python -m factorix.ingestion` và worker tiêu thụ `factorix.telemetry.ingest.q`: epoch fence → UID idempotency → ghi TDengine → NOTIFY |
| `transport/` | HTTP routers (`http/routers/*`), WebSocket hub/stream, `spa.py` (gzip asset), background workers (`background/`: leader lock, notify bridge, health loop) |
| `adapters/` | Cầu nối tới package/format bên ngoài (`legacy_pg_telemetry`) |

Nguyên tắc sở hữu (ADR-017, trong [`docs/README.md`](../docs/README.md)):

- **PostgreSQL** sở hữu control plane: tài sản, signal, connection, data model, storage design/binding, catalog, outbox/inbox.
- **TDengine** sở hữu chuỗi thời gian: subtable vật lý theo `storage_physical_registry`.
- Dữ liệu OT thu tại Edge đi theo đường `acquisition → RabbitMQ → ingestion → TDengine → NOTIFY → WebSocket`.
  Dữ liệu đồng bộ sang Center đi qua outbox và inbox riêng trong `application/replication/`.
- Khi mã và tài liệu lệch nhau, mã là nguồn sự thật; hợp đồng wire format nằm ở `docs/README.md` Phần III.

Chạy thử (từ repo root, sau khi đã có PostgreSQL/RabbitMQ/TDengine):

```powershell
$env:PYTHONPATH = "apps/center/src;apps/acquisition/src;apps/shared/src"
python -m uvicorn factorix.main:app --host 0.0.0.0 --port 8080
```

Migration: `cd apps/center; python -m alembic upgrade head` (head hiện tại `0040_output_policy`).

Test: `apps/center/tests/unit` (không cần DB), `apps/center/tests/contracts` (golden wire format + route table),
`apps/center/tests/integration` (cần stack thật, marker `integration`).

## `apps/acquisition` — thu thập OT tại chỗ

Package `factorix_acquisition`, chạy bằng `python -m factorix_acquisition`. Đây là tiến trình duy nhất chạm tới
thiết bị OT; nó thay thế daemon Edge cũ (ADR-006).

| Tệp | Trách nhiệm |
|---|---|
| `runtime.py` | Vòng đời worker, supervisor tác vụ, heartbeat, phản ứng với config revision |
| `connectors/` | Modbus TCP, OPC UA, MQTT, HTTP(S) pull, WebSocket, Siemens S7, Mitsubishi MC, EtherNet/IP, Omron FINS, Beckhoff ADS, BACnet/IP và SQL/Database |
| `jobs.py` | Lập lịch job theo connection, backoff, `collect_now`, health |
| `mapping.py` | Ánh xạ giá trị thô → `CanonicalObservation` (kiểu, chất lượng, đơn vị) |
| `spool.py` | SQLite WAL có giới hạn dung lượng cho mẫu cần ghi bền và phát lại |
| `publisher.py` | Publish lên RabbitMQ (publisher confirm, epoch fencing), quản lý backlog |
| `config_provider.py` | Đọc control plane trực tiếp từ PostgreSQL + `LISTEN/NOTIFY` (không polling HTTP) |
| `pg_control.py` | Ghi trạng thái runtime/commissioning vào PostgreSQL, phát NOTIFY |
| `commissioning.py` | Kết nối thử, đọc mẫu, kiểm tra tag cho wizard |
| `replay.py` | Phát lại qua RabbitMQ theo epoch và tải đường truyền trực tiếp |
| `timeutil.py`, `aio.py` | Đồng bộ thời gian, tiện ích async |

Đường gửi trực tiếp dùng hàng đợi RAM có giới hạn. Khi RabbitMQ từ chối vì đầy hàng đợi, publisher giữ
mẫu trong RAM và giảm nhịp gửi. Khi broker mất kết nối, publisher cố ghi mẫu vào spool SQLite.
Riêng MQTT `ALL_EVENTS` ghi bền trước khi xác nhận với nguồn. Phát lại ưu tiên dữ liệu trực tiếp,
nên mẫu cũ có thể đến sau mẫu mới. Xác nhận của RabbitMQ chỉ cho biết broker đã nhận dữ liệu.

Theo dõi `gap_rejected`, `overflow_dropped` và `spool_expired`. Hết thời gian chờ, đầy đĩa, quá hạn lưu hoặc
tiến trình dừng đột ngột khi còn mẫu trong RAM đều có thể gây mất mẫu.

## `apps/shared` — hợp đồng dùng chung

`factorix_core` chỉ chứa thứ cả hai phía phải hiểu giống nhau:

- `contracts/notify.py` — tên kênh `LISTEN/NOTIFY` và payload.
- `contracts/runtime_status.py` — enum/bảng trạng thái runtime dùng chung.
- `tdengine/naming.py`, `tdengine/sql.py` — quy tắc đặt tên database/stable/subtable và sinh DDL.
- `time.py` — chuyển đổi UTC/µs dùng chung.

Không đặt logic nghiệp vụ ở đây; thay đổi trong package này là thay đổi hợp đồng giữa hai tiến trình.

## `apps/web` — Web Console

SPA cho appliance. Khi build production, `Dockerfile` chạy `npm run build` rồi Center phục vụ `dist/` từ
`FACTORIX_WEB_DIST` trên cùng cổng API (`:8080`), nên trình duyệt gọi `/api/v1/*` và WebSocket `/stream` cùng origin.

**Stack:** React 18, TypeScript 5, Vite 5, TailwindCSS 3, React Router 6, ECharts 5 (biểu đồ), `@xyflow/react` +
`elkjs` (Knowledge Graph), `react-grid-layout` (canvas Dashboard Studio), `lucide-react` (icon). Phiên bản ghim:
`package.json` + `package-lock.json`.

### Lệnh

| Lệnh | Việc |
|---|---|
| `npm ci` | Cài đúng phiên bản khoá trong `package-lock.json` |
| `npm run dev` | Vite dev server cổng 3000 (`--host`) |
| `npm run check` | Chỉ type-check (`tsc --noEmit`) — gate CI `web-build` |
| `npm run build` | `tsc && vite build` vào `dist/` — gate CI `web-build` |
| `npm run preview` | Phục vụ `dist/` đã build ở cổng 3000 |

### Proxy của dev server (`vite.config.ts`)

| Đường dẫn | Đích | Biến ghi đè |
|---|---|---|
| `/api` | `http://127.0.0.1:8080` | `FACTORIX_BACKEND_TARGET` |
| `/stream` | `ws://127.0.0.1:8080` | `FACTORIX_WS_TARGET` |

`src/lib/liveStream.ts` nối `/stream` trên chính host của trang, nên dev server hiển thị push trực tiếp giống appliance.
Nếu socket không mở được, UI tự lùi về polling REST (`src/lib/connectivity.ts`).

### Bố cục `src/`

| Thư mục / tệp | Nội dung |
|---|---|
| `App.tsx`, `main.tsx` | Route (mọi trang trừ `01_Overview` và `NotFound` đều lazy-load), auth guard, app shell |
| `api/` | HTTP client dùng chung |
| `components/` | `shell/` (Sidebar, Topbar, tìm kiếm), `modals/`, `charts/`, `tree/`, `common/` |
| `features/auth/` | Đăng nhập, đặt lại mật khẩu, auth context (`RequireAuth`, `GuestOnly`) |
| `features/dashboard/` | Dashboard Studio: document model, widget registry + widget, canvas, source picker, runtime |
| `features/edge/` | Kết nối Center, danh sách instance, trạng thái đồng bộ |
| `features/installation/` | `useInstallation` — trạng thái setup/lần chạy đầu dùng cho route guard |
| `lib/` | `liveStream`, `connectivity`, `protocols`, `commissioning`, `format`, `catalogSync`, `storagePhysicalApi`, `impactApi` |
| `pages/` | Mỗi màn hình một thư mục (bảng dưới) |
| `store/AppContext.tsx` | State toàn ứng dụng và đăng ký live |
| `types/`, `utils/` | Kiểu và tiện ích dùng chung |

### Màn hình (`src/pages/`)

| Thư mục | Route |
|---|---|
| `01_Overview` | `/overview` |
| `02_FactoryStructure` | `/factory/structure` |
| `04_KnowledgeGraph` | `/factory/graph` |
| `05_Connections` | `/collector/connections` |
| `06_AddDataWizard` | `/collector/add-data` |
| `08_SignalsCatalog` | `/collector/signals` |
| `13_DataModels` | `/models` |
| `storage-management` | `/historian/storage`, `/historian/storage/create`, `/historian/storage/bulk`, `/historian/storage/edit/:objectId`, `/historian/storage/object/:objectId` |
| `historian` | `/historian/historian` |
| `15_Dashboards` | `/dashboards`, `/dashboards/:dashboardId`, `/dashboards/:dashboardId/edit` |
| `16_Edge` | `/edge/connection`, `/edge/instances`, `/edge/instances/:edgeId`, `/edge/sync` |
| `Setup` | `/setup` (thiết lập lần đầu; `/login`, `/register`, `/forgot-password`, `/reset-password` là route công khai) |
| `features/integrations` | `/integrations/explorer`, `/integrations/applications`, `/integrations/outputs`, `/integrations/deliveries` |
| `features/alarms` | `/alarms/active`, `/alarms/history`, `/alarms/rules` |
| `features/reports` | `/reports/library`, `/reports/generated`, `/reports/schedules` |
| `features/administration` | `/administration/users`, `/administration/audit`, `/administration/settings`, `/administration/health` |
| `Administration` | `/administration/software-updates` |
| `FutureModules` | `/analytics` và fallback của Administration |
| `NotFound` | Route không khớp |

URL cũ (`/signals`, `/acquisition/*`, `/historian/explorer`, `/topology`, `/knowledge-graph`, `/live/*`, …) và các alias
(`/assets/structure`, `/assets/graph`, `/factory/layout`, `/collector/edges`, `/collector/diagnostics`) được chuyển hướng
giữ nguyên query string (`RedirectWithQuery` trong `App.tsx`).
Loại widget, giới hạn và theme của Dashboard Studio lấy từ backend (`GET /api/v1/dashboards/widget-types`).

## Quy ước chung

- Python 3.12, `ruff` line-length 120. `apps/center` và `apps/acquisition` có `pyproject.toml` riêng (kèm `pythonpath`
  cho pytest); `apps/shared` **không** có packaging metadata — `apps/shared/src` vào `PYTHONPATH` qua `pytest.ini` gốc,
  `conftest.py` gốc và `ENV PYTHONPATH` của `Dockerfile`.
- Import một chiều: `factorix_acquisition` dùng được phần thuần của Center (`factorix.domain.*`, `factorix.platform.*`,
  `factorix.application.health.health_service`), còn `factorix` **không** import `factorix_acquisition`. Hợp đồng dùng chung
  nằm ở `factorix_core` (NOTIFY, runtime status, đặt tên/DDL TDengine) hoặc wire format.
- Test tích hợp đặt dưới `*/tests/integration`, mang marker `integration` và **từ chối** chạy vào DB production
  (`tests/integration_guard.py`).
- Bố cục thư mục và luồng dữ liệu chi tiết: [`README.md`](../README.md); quyết định kiến trúc: [`docs/README.md`](../docs/README.md);
  hướng dẫn theo màn hình: [`wiki/README.md`](../wiki/README.md).
