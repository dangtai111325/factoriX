# `apps/` — bốn tiến trình của FactoriX

Repository chứa bốn package độc lập, cùng được đóng vào **một image duy nhất** (`factorix:latest`) và được
`infrastructure/docker/entrypoint.sh` khởi động theo *vai* của installation (`EDGE`, `CENTER`, `STANDALONE`).
Không có HTTP nội bộ giữa các tiến trình: chúng nói chuyện qua PostgreSQL (`LISTEN/NOTIFY`), RabbitMQ và TDengine.

| Package | Tên phân phối | Vai trò | Ngôn ngữ / runtime |
|---|---|---|---|
| `apps/center` | `factorix-center` | API + WebSocket + ingestion + replication + dashboard + storage/historian | Python 3.12, FastAPI |
| `apps/acquisition` | `factorix-acquisition` | Thu thập OT đa giao thức, spool bền vững, publish telemetry | Python 3.12 |
| `apps/shared` | `factorix-core` | Hợp đồng dùng chung: NOTIFY, runtime status, đặt tên/SQL TDengine, thời gian | Python 3.12 |
| `apps/web` | `factorix-iiot-frontend` | Web Console (React 18 + TypeScript + Vite) | Node 22 build, tĩnh trong image |

## `apps/center` — control plane, ingestion và read-side

Điểm vào: `factorix.main:app` → `factorix.transport.app:app` (FastAPI, phục vụ cả REST `/api/v1/*`, WebSocket
`/stream`, probe `/health/live` `/health/ready`, và SPA đã build).

Thư mục gốc của package (`src/factorix/`):

| Thư mục | Trách nhiệm |
|---|---|
| `domain/` | Mô hình thuần: `CanonicalObservation`, signal state, quality/freshness, epoch, quy ước UID |
| `application/` | Bounded context: `collector`, `dashboards`, `fleet`, `health`, `history`, `ingestion`, `installation`, `live`, `replication`, `reset` |
| `modules/` | 31 mô-đun hạ tầng dùng chung: `data_models`, `storage_revisions`, `storage_bindings`, `historian_service`, `history_repository`, `live_state`, ... |
| `platform/` | Cổng ra ngoài: `broker.py` (RabbitMQ), `tdengine.py` (WebSocket SQL), PostgreSQL, settings |
| `ingestion/` | Worker tiêu thụ `factorix.telemetry.ingest.q`: epoch fence → UID idempotency → ghi TDengine → NOTIFY |
| `transport/` | HTTP routers, WebSocket hub/stream, background workers (leader lock, notify bridge, replication) |
| `adapters/` | Cầu nối tới package/format bên ngoài |

Nguyên tắc sở hữu (ADR-017, trong [`docs/README.md`](../docs/README.md)):

- **PostgreSQL** sở hữu control plane: tài sản, signal, connection, data model, storage design/binding, catalog, outbox/inbox.
- **TDengine** sở hữu chuỗi thời gian: subtable vật lý theo `storage_physical_registry`.
- Mọi ghi telemetry đi qua một đường: `acquisition → RabbitMQ → ingestion → TDengine → NOTIFY → WebSocket`.
- Khi mã và tài liệu lệch nhau, mã là nguồn sự thật; hợp đồng wire format nằm ở `docs/README.md` Phần III.

Chạy thử (từ repo root, sau khi đã có PostgreSQL/RabbitMQ/TDengine):

```powershell
$env:PYTHONPATH = "apps/center/src;apps/acquisition/src;apps/shared/src"
python -m uvicorn factorix.main:app --host 0.0.0.0 --port 8080
```

Migration: `cd apps/center; python -m alembic upgrade head` (head hiện tại `0024_catalog_revision_allocator`).

Test: `apps/center/tests/unit` (không cần DB), `apps/center/tests/contracts` (golden wire format + route table),
`apps/center/tests/integration` (cần stack thật, marker `integration`).

## `apps/acquisition` — thu thập OT tại chỗ

Package `factorix_acquisition`, chạy bằng `python -m factorix_acquisition`. Đây là tiến trình duy nhất chạm tới
thiết bị OT; nó thay thế daemon Edge cũ (ADR-006).

| Tệp | Trách nhiệm |
|---|---|
| `runtime.py` | Vòng đời worker, supervisor tác vụ, heartbeat, phản ứng với config revision |
| `connectors/` | 5 giao thức: Modbus TCP/RTU, OPC UA, MQTT, HTTP(S) pull, WebSocket |
| `jobs.py` | Lập lịch job theo connection, backoff, `collect_now`, health |
| `mapping.py` | Ánh xạ giá trị thô → `CanonicalObservation` (kiểu, chất lượng, đơn vị) |
| `spool.py` | SQLite WAL spool: ghi bền vững trước khi ACK broker, replay sau sự cố, giới hạn dung lượng |
| `publisher.py` | Publish lên RabbitMQ (publisher confirm, epoch fencing), quản lý backlog |
| `config_provider.py` | Đọc control plane trực tiếp từ PostgreSQL + `LISTEN/NOTIFY` (không polling HTTP) |
| `pg_control.py` | Ghi trạng thái runtime/commissioning vào PostgreSQL, phát NOTIFY |
| `commissioning.py` | Kết nối thử, đọc mẫu, kiểm tra tag cho wizard |
| `replay.py` | Phát lại spool theo epoch sau khi Center/TDengine trở lại |
| `timeutil.py`, `aio.py` | Đồng bộ thời gian, tiện ích async |

Bất biến quan trọng: **không mất mẫu đã nhận**. Spool ghi trước, publish sau; nếu broker hoặc TDengine hỏng, dữ liệu
nằm lại spool và được phát lại theo epoch, không đảo thứ tự.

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
| `App.tsx`, `main.tsx` | Route (mọi trang trừ Overview đều lazy-load), auth guard, app shell |
| `api/` | HTTP client dùng chung |
| `components/` | `shell/` (Sidebar, Topbar, tìm kiếm), `modals/`, `charts/`, `tree/`, `common/` |
| `features/auth/` | Đăng nhập, thiết lập lần đầu (`/register`), đặt lại mật khẩu, auth context |
| `features/dashboard/` | Dashboard Studio: document model, widget registry + widget, canvas, source picker, runtime |
| `lib/` | Live stream, trạng thái kết nối, helper protocol/commissioning, định dạng |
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
| `FutureModules` | "Coming soon" cho `/alarms`, `/analytics`, `/reports`, `/administration` |
| `NotFound` | Route không khớp |

URL cũ (`/signals`, `/acquisition/*`, `/historian/explorer`, …) được chuyển hướng giữ nguyên query string (`App.tsx`).
Loại widget, giới hạn và theme của Dashboard Studio lấy từ backend (`GET /api/v1/dashboards/widget-types`).

## Quy ước chung

- Python 3.12, `ruff` line-length 120; mỗi package có `pyproject.toml` riêng với `pythonpath` cho pytest.
- Không import chéo `factorix` ↔ `factorix_acquisition`; chỉ chia sẻ qua `factorix_core` hoặc hợp đồng wire.
- Test tích hợp đặt dưới `*/tests/integration`, mang marker `integration` và **từ chối** chạy vào DB production
  (`tests/integration_guard.py`).
- Bố cục thư mục và luồng dữ liệu chi tiết: [`README.md`](../README.md); quyết định kiến trúc: [`docs/README.md`](../docs/README.md);
  hướng dẫn theo màn hình: [`wiki/README.md`](../wiki/README.md).
