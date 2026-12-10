# Review operations — lớp tài liệu `apps/` · `infrastructure/` · `tests/`

Ghi chép cách rà ba README của worktree harness (baseline `5bb8200`) và những gì đã kiểm chứng. Mục tiêu: lần sau
ai chạm vào ba tệp này biết chính xác *kiểm tra ở đâu* và *được phép chạy gì*.

## Phạm vi

| Tệp | Vai trò |
|---|---|
| `apps/README.md` | Bốn package, ranh giới import, bố cục `src/`, màn hình web |
| `infrastructure/README.md` | Image, trình tự `entrypoint.sh`, schema, hai công cụ sao lưu, biến môi trường |
| `tests/README.md` | Simulator, benchmark, hai lớp guard, chọn test theo tầng |
| `harness/knowledge/review-operations.md` | Tệp này |

Nguyên tắc: **chỉ đọc**. Không sửa mã/app/config/CI/test, không chạy test sản phẩm, không chạy gì trỏ vào appliance
thật, không commit/push. Mọi khẳng định dưới đây là kiểm tra tĩnh (đọc mã + `git show`), không phải kết quả chạy.

## Cách rà một mục

1. Đọc mục trong README, tách thành các khẳng định kiểm chứng được (tên tệp, route, cổng, biến, phiên bản, thứ tự bước).
2. Đối chiếu với nguồn sự thật tương ứng (bảng dưới), ưu tiên mã hơn tài liệu.
3. Sai → sửa tại chỗ, giữ nguyên anchor/heading; đúng nhưng thiếu → bổ sung ngắn, không viết lại mục.
4. Không suy diễn hành vi runtime từ tài liệu khác; nếu chỉ có bằng chứng yếu thì ghi vào *caveats* thay vì khẳng định.

## Bảng đối chiếu (nguồn sự thật)

| Khẳng định trong README | Nguồn kiểm chứng |
|---|---|
| Vai installation `EDGE` / `CENTER` | `apps/center/src/factorix/application/installation/capabilities.py` (`ROLES`, `_ROLE_CAPABILITIES`), `.../service.py:validate_role` |
| Tên phân phối từng package | `apps/center/pyproject.toml`, `apps/acquisition/pyproject.toml`, `apps/web/package.json`; `apps/shared` **không** có `pyproject.toml` |
| Điểm vào Center | `apps/center/src/factorix/main.py` → `factorix.transport.app:app` |
| `/health/live`, `/health/ready`, `/stream` | `transport/http/routers/probes.py`, `transport/ws/stream.py` |
| Số mô-đun `modules/` | `ls apps/center/src/factorix/modules` (31 tệp + `__init__.py`) |
| Alembic head | `apps/center/migrations/versions/` (`0024_catalog_revision_allocator`) |
| Danh sách tệp acquisition, 5 connector | `apps/acquisition/src/factorix_acquisition/`, `.../connectors/` |
| Ranh giới import | `grep -rhoE "from factorix[a-z_.]*" apps/acquisition/src` (chỉ `domain`/`platform`/`application.health.health_service`); Center không import `factorix_acquisition` |
| Route web, alias, redirect | `apps/web/src/App.tsx`, `apps/web/src/pages/`, `apps/web/src/features/` |
| Proxy dev server, script npm | `apps/web/vite.config.ts`, `apps/web/package.json` |
| `widget-types` | `transport/http/routers/dashboards.py` (`{_BASE}/widget-types`) |
| Hai tầng image, tập COPY, ENV | `Dockerfile`, `docker-compose.yml` |
| Trình tự khởi động, cổng, volume | `infrastructure/docker/entrypoint.sh` |
| Role + database khi cài | `infrastructure/docker/bootstrap_db.py` |
| Công cụ sao lưu | `infrastructure/docker/backup.sh`, `infrastructure/docker/backup_appliance.ps1` |
| Cổng/CLI simulator | `tests/simulators/__main__.py` (defaults), `docker-compose.test.yml` (service `simulators`) |
| Hai lớp guard | `tests/integration_guard.py`, `apps/center/tests/integration/conftest.py`, `apps/acquisition/tests/integration/{conftest.py,acq_int_helpers.py}` |
| Job CI và lệnh test | `.github/workflows/ci.yml` (`python-unit`, `web-build`, `storage-integration`), `pytest.ini` |

## Chọn test theo tầng (selector an toàn, không chạm production)

| Tầng | Lệnh | Hạ tầng |
|---|---|---|
| unit + contract (Center) | `python -m pytest apps/center/tests/unit apps/center/tests/contracts -q` | không |
| unit (acquisition) | `python -m pytest apps/acquisition/tests/unit -q` | không |
| chốt an toàn + simulator | `python -m pytest tests/safety tests/simulators -q` | không |
| đúng bằng job `python-unit` | `python -m pytest apps/center/tests/unit apps/center/tests/contracts apps/acquisition/tests/unit tests/safety tests/simulators -q` | không |
| mặc định theo `testpaths` | `python -m pytest -q` | không |
| một tệp cụ thể | `python -m pytest apps/center/tests/contracts/test_route_table.py -q` | không |
| integration (job `storage-integration`) | `python -m pytest apps/center/tests/integration apps/acquisition/tests/integration -q` | PostgreSQL 17 + RabbitMQ 4.4 + TDengine 3.4.3.9 test |
| web (job `web-build`) | `cd apps/web; npm ci; npm run check; npm run build` | Node 22 |

`-m integration` không bắt buộc: `pytest_collection_modifyitems` trong hai `tests/integration/conftest.py` gắn marker cho
mọi test dưới thư mục đó, nên chọn theo đường dẫn là đủ.

Trước khi chạy tầng integration, guard yêu cầu `FACTORIX_ENVIRONMENT=test`,
`FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB`, DSN trỏ DB/host test; guard `pytest.exit(returncode=4)` chặn
mọi cấu hình trông giống appliance thật. **Không** đặt `FACTORIX_TEST_ALLOW_PRODUCTION_TARGETS` để lách guard này.

## Caveats còn lại

- Không có test nào được chạy trong lượt rà này (đúng giới hạn brief). Toàn bộ là kiểm tra tĩnh; chưa xác nhận hành vi
  runtime như mã thoát `4` của `pytest.exit` hay việc mount `dist/`.
- Tên volume `factorix_factorix-data` suy ra từ `name: factoriX` + volume `factorix-data` của Compose; tên thực tế phụ
  thuộc project name (lowercase của Compose) và có thể bị `COMPOSE_PROJECT_NAME` ghi đè. README ghi theo hướng này.
- `docs/README.md` chỉ được đối chiếu *anchor* (Phần III — Hợp đồng, Phần IV — Vận hành, Phần VI — Kiểm thử); nội dung
  từng hợp đồng không nằm trong phạm vi sở hữu của lượt rà.
- `apps/web` không có script lint/test; gate CI duy nhất của web là `tsc --noEmit` + `vite build`.
- Ba README chỉ nêu head migration `0024_catalog_revision_allocator`; nếu thêm migration mới, cập nhật cả
  `apps/README.md` lẫn `infrastructure/README.md` (hai chỗ cùng nhắc head).
