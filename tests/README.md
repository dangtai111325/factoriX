# `tests/` — simulator OT, benchmark và guard an toàn

Thư mục này chứa các thành phần kiểm thử **dùng chung cho toàn repo** (không phải test của một package cụ thể).
Unit/contract test nằm trong `apps/*/tests`; ở đây là môi trường giả lập, đo tải và các chốt an toàn.

```
tests/
├── integration_guard.py       # chặn test tích hợp chạy vào database/queue không phải ephemeral
├── load/bench_pipeline.py     # benchmark end-to-end (acquire → broker → TDengine → API)
├── safety/                    # test chốt an toàn, chạy trong CI job python-unit
│   ├── test_destructive_guard.py
│   └── test_integration_guard.py
└── simulators/                # 5 giao thức OT + MQTT broker nội bộ, dùng cho E2E và dev
    ├── ot_simulators.py
    ├── mqtt_broker.py
    └── test_simulators.py
```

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
Trong stack test, service `sim` của `docker-compose.test.yml` chạy cùng suite này.

Dùng khi phát triển giao diện hoặc kiểm tra connector mà không cần thiết bị thật:

```powershell
python -m tests.simulators
# rồi trỏ connection tới 127.0.0.1:<cổng> (hoặc host.docker.internal khi chạy trong container)
```

## `load/bench_pipeline.py` — đo tải

Kịch bản benchmark ghi N quan sát qua pipeline thật và báo throughput/latency theo từng chặng
(spool → publish → ingest → TDengine → NOTIFY). Dùng để so sánh trước/sau một tối ưu, không phải test hồi quy:

```powershell
$env:PYTHONPATH = ".;apps/center/src;apps/acquisition/src;apps/shared/src"
python tests/load/bench_pipeline.py --help
```

## `integration_guard.py` — chốt an toàn

Mọi test dưới `apps/*/tests/integration` đi qua hai lớp, cả hai đều **dừng** lệnh chạy trước khi test chạm dữ liệu.

**Lớp 1 — `refuse_production_targets()` gọi từ `pytest_configure` (trước khi collect test):** dừng với `exit 4` nếu

- host là tên service production: `factorix-postgres`, `factorix-rabbitmq`, `factorix-tdengine`, `factorix-appliance`,
  `factorix`;
- PostgreSQL trỏ database `factorix`, hoặc TDengine dùng database `factorix_ts` (`FACTORIX_TDENGINE_DB`);
- broker đã có consumer trên queue production (`factorix.telemetry.ingest.q`, `factorix.telemetry.live.q`), tức một
  FactoriX thật đang gắn vào — kiểm tra trực tiếp qua AMQP, không chỉ đọc URL;
- ngoại lệ duy nhất: `FACTORIX_TEST_ALLOW_PRODUCTION_TARGETS=YES_THIS_IS_NOT_PRODUCTION` (dùng khi cố ý chạy trên một
  bản copy appliance dùng lại đúng hostname).

**Lớp 2 — `assert_isolated_test_environment()` (fixture session, chạy cho mọi test):** bắt buộc

- `FACTORIX_ENVIRONMENT=test` và `FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB`;
- database PostgreSQL tên `*_test` (hoặc `factorix_test` / `factorix_ci` / `test_db`) và host thuộc
  `127.0.0.1` / `localhost` / `postgres-test` / `factorix-pg-test`; RabbitMQ cũng chỉ chấp nhận host test.

Nhờ vậy một lệnh `pytest -m integration` sai cấu hình sẽ **dừng**, không xoá dữ liệu thật.

## `safety/` — test chốt cấu hình

Chạy trong CI job `python-unit`, không cần DB:

| Test | Bảo vệ điều gì |
|---|---|
| `test_destructive_guard.py` | Không có đường nào trong mã/test thực thi `DROP`/`TRUNCATE` khi chưa bật cờ destructive |
| `test_integration_guard.py` | Guard từ chối DSN production, thiếu biến mục tiêu và broker đang phục vụ FactoriX thật |
| `apps/center/tests/unit/test_safety_guards.py` | Ảnh Docker của stack test trùng ảnh production; secret không bị commit |

## Chạy

```powershell
# nhanh, không cần hạ tầng
python -m pytest tests/safety tests/simulators -q

# tích hợp: cần stack test riêng (PostgreSQL 17 + RabbitMQ 4.4 + TDengine 3.4)
docker compose -f docker-compose.test.yml up -d
$env:FACTORIX_ENVIRONMENT = "test"
$env:FACTORIX_ENABLE_DESTRUCTIVE_TESTS = "YES_I_USE_EPHEMERAL_DB"
python -m pytest apps/center/tests/integration -m integration -q
docker compose -f docker-compose.test.yml down
```

Biến môi trường đầy đủ cho stack test: `.env.test.example`. Mô tả môi trường, golden contract và ma trận test:
[`docs/README.md`](../docs/README.md) Phần VI; quy trình CI: [`README.md`](../README.md) mục *Phát triển*.
