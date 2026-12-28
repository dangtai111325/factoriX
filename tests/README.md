# `tests/` — simulator OT, benchmark và guard an toàn

Thư mục này chứa các thành phần kiểm thử **dùng chung cho toàn repo** (không phải test của một package cụ thể).
Unit/contract test nằm trong `apps/*/tests`; ở đây là môi trường giả lập, đo tải và các chốt an toàn.

```
tests/
├── README.md
├── integration_guard.py       # chặn test tích hợp chạy vào database/queue không phải ephemeral
├── load/bench_pipeline.py     # benchmark in-process các chặng publish → ingest (không nối hạ tầng thật)
├── safety/                    # test chốt an toàn, chạy trong CI job python-unit
│   ├── test_destructive_guard.py
│   └── test_integration_guard.py
└── simulators/                # 5 giao thức OT + MQTT broker nội bộ, dùng cho E2E và dev
    ├── __init__.py, __main__.py
    ├── ot_simulators.py
    ├── mqtt_broker.py
    └── test_simulators.py
```

`tests/` **không** có `__init__.py`: `tests.simulators` là package thật, còn `tests.integration_guard` được import nhờ
`rootdir` nằm trên `PYTHONPATH` (`pytest.ini` + `PYTHONPATH=".:…"` của CI).

## Kiểm tra báo cáo bắt buộc

Lệnh `python -B tests/required_report.py <đường-dẫn-xml>` đọc kết quả JUnit sau khi pytest thành công. Dùng `--require <tên-ca>` cho từng ca cần kiểm tra đích danh. Chạy các nhóm Windows, Linux và container riêng theo [quy trình xác minh](../harness/runbooks/verification.md). Khi máy Windows thiếu quyền tạo liên kết tượng trưng, ghi nhận ca chưa chạy. Bài kiểm liên kết cứng vẫn phải chạy riêng.

## `simulators/` — 5 giao thức OT

`python -m tests.simulators` dựng một suite giả lập và in ra endpoint:

| Giao thức | Cổng mặc định | Ghi chú |
|---|---|---|
| Modbus TCP | 15020 | thanh ghi giữ/đầu vào, mô phỏng line AA10 |
| OPC UA | 14840 | namespace `urn:assy:sim:server`, tag có cấu trúc |
| MQTT | 11883 | broker nội bộ (`mqtt_broker.py`) + topic telemetry |
| HTTP(S) pull | 18443 | endpoint JSON theo lịch |
| WebSocket | 18765 | đẩy giá trị theo tick |

Cổng điều khiển `19000` cho phép đổi giá trị/trạng thái trong lúc chạy (dùng cho kịch bản E2E).
Trong `docker-compose.test.yml`, service **`simulators`** (profile `sim`) chạy cùng suite này với `--host 0.0.0.0` và
đúng bộ cổng trên — chỉ xuất hiện khi thêm `--profile sim`.

Dùng khi phát triển giao diện hoặc kiểm tra connector mà không cần thiết bị thật:

```powershell
python -m tests.simulators
# rồi trỏ connection tới 127.0.0.1:<cổng> (hoặc host.docker.internal khi chạy trong container)
```

## `load/bench_pipeline.py` — đo tải

Benchmark **in-process**: đẩy N quan sát qua code path thật (`ObservationPublisher.emit`/`flush_once`,
`IngestionWorker.handle_live_message`, phần dựng SQL của `PgIngestionStore` và `TDEngineClient`) nhưng **không** kết nối
RabbitMQ / PostgreSQL / TDengine — exchange, `execute_sql` và commit được thay bằng stub có độ trễ giả lập. Vì vậy số
liệu là obs/s và CPU ms/1000 obs cho hai chặng publish → ingest, **không** đi qua spool, TDengine thật hay NOTIFY thật.
Dùng để so sánh trước/sau một tối ưu, không phải test hồi quy:

```powershell
$env:PYTHONPATH = ".;apps/center/src;apps/acquisition/src;apps/shared/src"
python tests/load/bench_pipeline.py --help
```

## `integration_guard.py` — chốt an toàn

Mọi test dưới `apps/*/tests/integration` đi qua hai lớp, cả hai đều **dừng** lệnh chạy trước khi test chạm dữ liệu.

**Lớp 1 — `refuse_production_targets()` gọi từ `pytest_configure` (trước khi collect test):** dừng cả lượt chạy
bằng `pytest.exit(..., returncode=4)` nếu

- host là tên service production: `factorix-postgres`, `factorix-rabbitmq`, `factorix-tdengine`, `factorix-appliance`,
  `factorix`;
- PostgreSQL trỏ database `factorix`, hoặc TDengine dùng database `factorix_ts` (`FACTORIX_TDENGINE_DB`);
- broker đã có consumer trên queue production (`factorix.telemetry.ingest.q`, `factorix.telemetry.live.q`), tức một
  FactoriX thật đang gắn vào — kiểm tra trực tiếp qua AMQP, không chỉ đọc URL;
- giá trị kiểm tra lấy từ environment trước, rồi `.env` của thư mục làm việc; broker không truy cập được **không** bị coi
  là production (test sẽ tự fail ở bước sau);
- ngoại lệ duy nhất: `FACTORIX_TEST_ALLOW_PRODUCTION_TARGETS=YES_THIS_IS_NOT_PRODUCTION` (dùng khi cố ý chạy trên một
  bản copy appliance dùng lại đúng hostname).

**Lớp 2 — fixture session `_verify_test_isolation` của `apps/center/tests/integration/conftest.py`** (gọi lại
`refuse_production_targets()` rồi `assert_isolated_test_environment()` trước test đầu tiên, dọn `fxtest.*` khi hết
session), bắt buộc:

- `FACTORIX_ENVIRONMENT=test` và `FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB`;
- database PostgreSQL tên `factorix_test` / `factorix_ci` / `test_db`, hoặc kết thúc bằng `_test` / `-test`; host thuộc
  `127.0.0.1` / `localhost` / `postgres-test` / `factorix-pg-test`;
- `FACTORIX_RABBITMQ_URL` và `FACTORIX_RABBITMQ_MGMT_URL` chỉ nhận host `127.0.0.1` / `localhost` / `rabbitmq-test` /
  `factorix-rmq-test`; `FACTORIX_TDENGINE_DSN` chỉ nhận `127.0.0.1` / `localhost` / `tdengine-test` / `factorix-td-test`.

Phía acquisition, `acq_int_helpers.assert_isolated_test_env()` (dùng trong fixture `pg_pool`) **skip** khi thiếu
`FACTORIX_ENVIRONMENT=test` / cờ destructive / `FACTORIX_RABBITMQ_URL`, và **raise** nếu DSN không chứa `factorix_test`
hoặc host không thuộc `127.0.0.1` / `localhost` / `postgres-test`. Trước đó `conftest.py` nạp mặc định từ
`.env.test.example` bằng `os.environ.setdefault`, nên các cổng 15432 / 15673 / 16041 khớp đúng stack test.

Nhờ vậy một lệnh `pytest -m integration` sai cấu hình sẽ **dừng**, không xoá dữ liệu thật.

## `safety/` — test chốt cấu hình

Chạy trong CI job `python-unit`, không cần DB:

| Test | Bảo vệ điều gì |
|---|---|
| `test_destructive_guard.py` | `check_destructive_test_db_guard()`: chỉ cho phép tác vụ destructive khi có cờ `YES_I_USE_EPHEMERAL_DB` **và** tên DB thuộc `*_test` / `-test` / `*_ephemeral` / `-ephemeral` / `factorix_test` / `factorix_ci` / `test_db` / `ephemeral` |
| `test_integration_guard.py` | Guard từ chối DSN/host production, đọc `.env` của CWD, broker đang phục vụ FactoriX thật, opt-in, `pytest.exit`, và topology `fxtest.*` (chỉ dọn đúng prefix đó) |
| `apps/center/tests/unit/test_safety_guards.py` | Mặc định `COLLECTOR_MODE=acquisition` (Dockerfile / compose / entrypoint / Settings), `/api/v1/edge-sync/*` đã bỏ, không còn `TRUNCATE … CASCADE`, stack test dùng đúng ảnh production, Settings không có mặc định mail cá nhân |

## Chạy

| Tầng | Lệnh | Cần hạ tầng |
|---|---|---|
| unit + contract + safety + simulator (CI job `python-unit`) | `python -m pytest apps/center/tests/unit apps/center/tests/contracts apps/acquisition/tests/unit tests/safety tests/simulators -q` | không |
| mặc định theo `testpaths` của `pytest.ini` | `python -m pytest -q` | không |
| integration (CI job `storage-integration`) | `python -m pytest apps/center/tests/integration apps/acquisition/tests/integration -q` | có |
| web (CI job `web-build`) | `cd apps/web; npm ci; npm run check; npm run build` | Node 22 |

`-m integration` là tuỳ chọn: `pytest_collection_modifyitems` trong hai `tests/integration/conftest.py` tự gắn marker cho
mọi test dưới thư mục đó, nên chọn theo đường dẫn là đủ.

```powershell
# nhanh, không cần hạ tầng
python -m pytest tests/safety tests/simulators -q

# tích hợp: cần stack test riêng (PostgreSQL 17 + RabbitMQ 4.4 + TDengine 3.4.3.9)
docker compose -f docker-compose.test.yml up -d
$env:FACTORIX_ENVIRONMENT = "test"
$env:FACTORIX_ENABLE_DESTRUCTIVE_TESTS = "YES_I_USE_EPHEMERAL_DB"
python -m pytest apps/center/tests/integration -m integration -q
docker compose -f docker-compose.test.yml down
```

Thêm `--profile sim` cho `docker compose` nếu cần simulator OT. Không chạy các lệnh trên với DSN trỏ vào appliance thật.

Biến môi trường đầy đủ cho stack test: `.env.test.example`. Mô tả môi trường, golden contract và ma trận test:
[`docs/README.md`](../docs/README.md) Phần VI; quy trình CI: [`README.md`](../README.md) mục *Phát triển*.
