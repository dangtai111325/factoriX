# Review product — lớp tài liệu `README.md` · `wiki/README.md`

Ghi chép lượt rà hai tài liệu sản phẩm của worktree harness (baseline `5bb8200`) và những gì đã kiểm chứng.
Mục tiêu: lần sau ai sửa hai tệp này biết **kiểm tra ở đâu**, **điều gì đã đúng**, và **chỗ nào còn là khoảng trống
của sản phẩm** thay vì lỗi văn bản.

## Phiên bản 1.1.2

README hiện tập trung vào cài đặt, cập nhật và tra cứu. Hướng dẫn thao tác nằm ở [wiki](../../wiki/README.md). Đối chiếu nguồn qua [sổ kiểm tra](../catalog/doc-claims.jsonl). Các con số, số dòng, đường dẫn và mục lục dưới đây mô tả riêng mốc `5bb8200`, không phải danh mục hiện hành.

## Phạm vi

| Tệp | Vai trò |
|---|---|
| `README.md` | Wiki sản phẩm: kiến trúc, luồng dữ liệu, storage, dashboard, bảo mật, vận hành, phát triển |
| `wiki/README.md` | Hướng dẫn theo màn hình: quickstart, cây tài sản, collector, model, historian, dashboard, Edge–Center |
| `harness/knowledge/review-product.md` | Tệp này |

Nguyên tắc: **chỉ đọc nguồn**. Không sửa mã/app/config/CI, không chạy test sản phẩm, không gọi appliance thật,
không commit/push. Mọi khẳng định dưới đây là kiểm tra tĩnh (đọc mã, migration, workflow), không phải kết quả chạy.

## Cách rà một mục

1. Đọc mục, tách thành khẳng định kiểm chứng được: tên bảng, route, cổng, biến môi trường, nhãn UI, giới hạn số lượng.
2. Đối chiếu nguồn sự thật tương ứng trong bảng dưới; ưu tiên mã hơn tài liệu và ảnh chụp.
3. Sai → sửa tại chỗ, giữ nguyên heading/anchor và đường dẫn ảnh; đúng nhưng thiếu → bổ sung ngắn.
4. Hành vi chỉ suy ra từ tài liệu khác hoặc từ dữ liệu runtime → ghi vào *Caveats*, không khẳng định.

## Bảng đối chiếu theo mục

### `README.md`

| Mục | Đã kiểm chứng | Nguồn |
|---|---|---|
| Mở đầu | 19 ADR, 9 hợp đồng Phần III, Phần IV–VIII; liên kết `harness/START_HERE.md` | `docs/README.md` (mục lục/Phần III), `harness/START_HERE.md` |
| §1 Bản đồ chức năng | Menu `Asset Model → Asset Hierarchy` / `Knowledge Graph`, route và alias; mục `Edge` chia theo capability | `apps/web/src/App.tsx`, `apps/web/src/components/shell/Sidebar.tsx`, `application/installation/capabilities.py` |
| §2 Kiến trúc | 4 service Compose, cổng `8080` + `8443`, DB/broker/TSDB bind `127.0.0.1`; PostgreSQL 17 nhúng; role EDGE/CENTER điều khiển acquisition/ingestion; `collector_mode=edge` bị bỏ qua | `docker-compose.yml`, `Dockerfile`, `infrastructure/docker/entrypoint.sh`, `application/installation/{service,capabilities}.py` |
| §3.1 Đường đi quan sát | Exchange/queue, hai lane, prefetch 8/32, ACK sau commit, WS heartbeat | `platform/broker.py`, `platform/settings.py`, `ingestion/`, `transport/hub.py` |
| §3.2 Replay | AIMD: khởi đầu 500, trần code 2000, Compose đặt `FACTORIX_REPLAY_MAX_OBS_S=300`; ngưỡng dừng theo ready depth | `factorix_acquisition/replay.py`, `docker-compose.yml` |
| §4 Control plane | Bảng cấu hình, config revision suy ra từ `structure_sha256`, NOTIFY/LKG; bảng legacy Edge không còn dùng | `infrastructure/postgres/001_schema.sql`, migration `0002`–`0024`, `config_provider.py` |
| §5 Data Models v2 | `SPEC_VERSION=2`, 7 kiểu giá trị, sâu 16/2000 field; `output_groups.spec_json` JSONB, `model_state.body_text` TEXT có thứ tự | `domain/body.py`, migration `0007_data_model_v2`, `modules/data_models.py` |
| §6.1–6.2 Storage | `fx_t_<hex>`, `PRECISION us`, `CACHEMODEL last_row`; 4 chế độ ghi và tham số deadband/bucket | `modules/storage_*.py`, `modules/recording_policy.py`, migration `0008`+ |
| §6.3 Outbox | Unique `(tenant, db, subtable, event_key)`, lease 60 s, trạng thái PENDING/CONFIRMED/FAILED | `storage_record_outbox` (migration), `storage_model_recorder.py` |
| §6.4 Saga publish | `publish` trả **202**, trạng thái draft→…→PURGED, xóa cần `confirm_name`/`force` | `transport/http/routers/storage/td_objects.py`, `application/storage/service.py` |
| §7.1 Document | `SUPPORTED_SCHEMA_VERSIONS=(1,2)`, v2 `objects` + `layout_mode` grid/canvas; 3 loại source + `role` cho template | `application/dashboards/documents.py`, `registry.py`, `templates.py` |
| §7.2 Widget registry | **49 widget / 8 nhóm**, giới hạn 40 widget, 200 object, 400 binding, 1,5/2 MB | `application/dashboards/registry.py` (`_wt(...)` 49 lần) |
| §7.3 Vòng đời | Optimistic `version`, publish 422 `PUBLISH_BLOCKED`, delete 409 `NOT_ARCHIVED` trừ `force`; 8 template built-in theo role | `application/dashboards/service.py`, `templates.py`, `apps/web/src/pages/15_Dashboards/NewDashboardDialog.tsx` |
| §8 Chất lượng | Freshness FRESH/DELAYED/STALE/UNKNOWN/NO_DATA; `stale_after=max(2×interval,12 s)`; DELAY cap 300 s; connection `max(3×interval,30 s)` | `domain/quality.py`, `domain/signal_state.py`, `application/live/freshness_service.py` |
| §9 Bảo mật | `/setup` + `POST /api/v1/installation/setup` (role/admin/TLS), `X-Bootstrap-Token`, 403 `BOOTSTRAP_DENIED`, 409 `ADMIN_EXISTS`; PG Explorer role read-only + 9 bảng ẩn | `transport/http/routers/{installation,auth}.py`, `modules/identity.py`, `modules/postgres_explorer.py` |
| §10 Vận hành | `run-appliance.ps1` kiểm tra image/health/auth status; `GET /api/v1/edges` là runtime collector cục bộ; fleet ở `/api/v1/fleet/edges` | `run-appliance.ps1`, `transport/http/routers/{collector_status,fleet}.py` |
| §11 Phát triển | Bố cục `apps/`, harness; `pytest.ini`; CI 3 job, single-head + round-trip `0012_outbox_confirmed_index` | `pytest.ini`, `.github/workflows/ci.yml`, `apps/center/migrations/versions/` |
| §12 PC03 | Số liệu do chủ dự án ghi nhận; không kiểm chứng được từ mã | ghi chú runtime trong tài liệu |
| §13 Thuật ngữ | Appliance 4 container **hoặc** 1 container + PG nhúng; EDGE/CENTER; `apps/center` dùng cho cả hai vai | `docker-compose.yml`, `entrypoint.sh`, `capabilities.py` |
| §14 Nghiệm thu | Gate CI, migration một head, storage integration sau `python-unit` | `.github/workflows/ci.yml` |

### `wiki/README.md`

| Chương | Đã kiểm chứng | Nguồn |
|---|---|---|
| §0 Quickstart | `/setup` chọn Edge/Center + Setup code; `8080` console, `8443` peer; `docker compose up -d --build` | `apps/web/src/pages/Setup/SetupPage.tsx`, `RequireAuth.tsx`, `docker-compose.yml` |
| §1 Kiến trúc & Overview | Role EDGE thu thập, CENTER không thu thập; `collector_mode` legacy; badge vai trò, Ctrl+K | `capabilities.py`, `entrypoint.sh`, `components/shell/{Topbar,SearchModal}.tsx` |
| §2 Cây tài sản | `Asset Model → Asset Hierarchy`, `Knowledge Graph`, lifecycle/archive | `App.tsx`, `pages/02_FactoryStructure/`, `pages/04_KnowledgeGraph/` |
| §3 Connections & Add Data | 5 giao thức; wizard đúng 5 bước "Choose target resource / Select data source / Source address / Map fields / Review & start" | `pages/06_AddDataWizard/AddDataWizardPage.tsx` |
| §4 Data Models & Rules | Tab Basics/Body/Rule/Review, panel **Live body**, mục **Outputs** "Coming soon", **Duplicate to resources…**; 53 hàm/5 nhóm | `pages/13_DataModels/`, `domain/rules.py` |
| §5 Storage & Historian | Mode **Raw / Stored / Reconstructed** (API `operational`/`recorded`/`reconstructed`), 8 series, tab Trend/Records/Events/Exports, 1.500 hàng, nhãn replica | `pages/historian/historianModel.ts`, `HistorianExplorerPage.tsx`, `historian_service.py` |
| §6 Dashboard | Grid v1 / Canvas v2; dialog chỉ có 2 blank + template tenant; 49 widget/8 nhóm, 82 symbol/11 nhóm | `NewDashboardDialog.tsx`, `registry.py`, `symbols.py`, `templates.py` |
| §7 Edge–Center | Probe host+cổng (`8080` khám phá → TLS `8443` + fingerprint), `Edge Detail → Overview` = 7-Axis, policy `LOCAL_ONLY/LATEST/FULL_HISTORY`, capture bền vững, `CLEAR TELEMETRY` | `AddEdgeDialog.tsx`, `application/fleet/service.py:probe_edge`, `EdgeDetailPage.tsx`, `applications/replication/*` |
| §8 Vận hành | Backup gồm PG (ngoài/nhúng), TDengine, spool, TLS, manifest; advisory lock `74200901`; `8443` không chạy worker | `infrastructure/docker/backup_appliance.ps1`, `transport/background/leader.py`, `entrypoint.sh` |

## Hợp đồng người dùng đã chốt trong tài liệu

| Chủ đề | Giá trị đúng |
|---|---|
| Cổng appliance | `8080` console/API/WS; `8443` TLS peer (pairing/replication), không dành cho người vận hành |
| Khởi tạo | `/setup` → `POST /api/v1/installation/setup` (201): `role`, `display_name`, `timezone`, `advertised_endpoint`, `admin{email,password}`, header `X-Bootstrap-Token` nếu bật |
| Vai | Chỉ `EDGE` \| `CENTER`; capability quyết định menu Edge và quyền thu thập |
| `GET /api/v1/edges` | Runtime collector cục bộ (`role='acquisition'`); health `NOT_ENROLLED\|OFFLINE\|DEGRADED\|ONLINE` |
| Fleet | `GET/POST /api/v1/fleet/*`; `POST /api/v1/edges` cũ trả `410 LEGACY_EDGE_RETIRED` |
| Legacy sync | `/api/v1/edge-sync/*` luôn `410 EDGE_SYNC_DISABLED` |
| Historian API | ≤ 20 series, ≤ 5.000 điểm, ≤ 366 ngày; export 100.000 hàng, hết hạn 7 ngày → `410 EXPORT_EXPIRED` |
| Historian UI | ≤ 8 series; `Raw`/`Stored`/`Reconstructed`; trang Stored tối đa 1.500 hàng |
| Dashboard | 40 widget, 10 biến, 400 ref resolve, 366 ngày; schema 1 & 2; export `factorix.dashboard` v1 |
| Widget / symbol / template | 49 widget · 8 nhóm; 82 symbol · 11 nhóm; 8 template built-in theo role (backend) |
| PostgreSQL Explorer | `SET TRANSACTION READ ONLY` + role `factorix_explorer_ro`; ẩn `alembic_version`, `admin_accounts`, `secret_store`, `sessions`, `password_reset_codes`, `login_throttle`, `audit_events`, `peer_trust`, `pairing_sessions` |
| CI | `python-unit` (1 head) → `web-build`, `storage-integration` (upgrade → downgrade `0012_outbox_confirmed_index` → upgrade) |

## Khoảng trống và điểm cần theo dõi

1. **Template built-in không chọn được trên UI.** `NewDashboardDialog` gọi `listTemplates({include_builtin:false})`; 8 template chỉ có qua API/backend. Tài liệu đã ghi rõ thay vì hứa hẹn trong dialog.
2. **Clear Telemetry không có nút trên Web Console.** `Revert To Zero` đã bị vô hiệu vĩnh viễn (410); reset chọn lọc chỉ qua `POST /api/v1/admin/telemetry-reset`. Wiki ghi đúng thực tế này.
3. **Hai cách đọc "Edge".** `GET /api/v1/edges` là collector cục bộ, không phải danh sách fleet; dễ nhầm nếu chỉ đọc tên route.
4. **`FACTORIX_COLLECTOR_MODE` vẫn còn trong Compose nhưng bị bỏ qua.** Daemon `factorix_edge` đã ngừng; để lại biến này là nợ cấu hình, không phải hành vi.
5. **`apps/README.md` còn nhắc vai `STANDALONE`** — mã chỉ có `EDGE`/`CENTER`. Tệp đó thuộc agent khác, ghi ở đây để không sửa chéo.
6. **Ảnh wiki chụp giao diện cũ ở vài chỗ** (nhãn `Recorded`, dialog template). Chú thích đã mô tả đúng luồng hiện tại; ảnh giữ nguyên để không phá đường dẫn.
7. **§12 PC03 là dữ liệu chủ dự án ghi nhận**, không suy ra từ mã; không dùng để kiểm tra cấu hình mặc định.
8. **`docs/README.md` Phần III** được đối chiếu theo mục lục/anchor; nội dung từng hợp đồng không thuộc phạm vi lượt rà này.

## Coverage

- `README.md`: **14/14 mục** đã đọc và đối chiếu; toàn bộ heading/anchor giữ nguyên, không đổi đường dẫn.
- `wiki/README.md`: **9/9 chương** (0–8) đã đọc; **33/33** tham chiếu `images/NN-*.png` giữ nguyên; heading không đổi.
- Không thêm dữ liệu khách hàng, secret, token hay số liệu runtime mới.

## Caveats

- Toàn bộ là kiểm tra tĩnh; chưa chạy test, chưa dựng stack, chưa thử pair/probe thật.
- Hành vi UI suy ra từ mã React (nhãn, thứ tự bước, giá trị mặc định), không phải từ ảnh chụp.
- `8080`/`8443` chỉ được kiểm tra ở mức cấu hình Compose/entrypoint, chưa xác nhận chứng chỉ hay listener trên máy thật.
- Nếu thêm migration mới, cập nhật đồng thời head trong `README.md` (§11.1, §11.4) và các README khác.
