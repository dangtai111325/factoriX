# Isolated Test & QA Environment Specification

> **Golden Safety Rule:** The production appliance container `factorix-appliance` (`:8080`, Docker volume `factorix-data`) and hardware OT host `pc03` (`192.168.2.108`) are **strictly off-limits** for automated/destructive tests. All development, fault injection, scale benchmarks, telemetry reset tests, backup/restore rehearsals (with `pc03` blocked), and Playwright E2E tests run exclusively on isolated Docker Compose stack **`docker-compose.test.yml`** (`project: factorix-storage-e2e` or `-p factorix-qa`).

---

## 1. Environment Separation Matrix

| Resource | Production / Live Target (DO NOT TOUCH) | Isolated Dev & QA Stack (`docker-compose.test.yml`) |
|---|---|---|
| Compose File | `docker-compose.yml` | `docker-compose.test.yml` |
| HTTP Web / API Port | `127.0.0.1:8080` (`factorix-appliance`) | `127.0.0.1:8081` (`factorix-test-appliance`, `--profile acceptance`) |
| Database Name | `factorix` (`127.0.0.1:5432`) | `factorix_test` (`127.0.0.1:15432`) |
| Destructive Test Flag | Unset / disallowed | `FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB` |
| PostgreSQL Volume | `factorix-pg-data` | Disposable volume `e2e_pg_data` (project-scoped) |
| RabbitMQ Service | `factorix-rabbitmq` (`:5672`, Mgmt `:15672`) | `rabbitmq-test` (`rabbitmq:4.4-management-alpine`, AMQP `127.0.0.1:15673`, Mgmt `127.0.0.1:15674`) |
| TDengine Service | `factorix-tdengine` (`:6041`) | `tdengine-test` (`tdengine/tsdb:3.4.3.9`, WebSocket `127.0.0.1:16041`) |
| OT Sources | Live `pc03` (`192.168.2.108`) | Isolated mock simulators in `tests/simulators/` (`--profile sim`: Modbus `:15020`, OPC UA `:14840`, MQTT `:11883`, HTTP `:18443`, WS `:18765`, Control `:19000`) |

### Starting the Full Isolated QA Stack (Non-Colliding Ports)
```powershell
docker compose -p factorix-qa -f docker-compose.test.yml --profile acceptance --profile sim up -d --build
```

---

## 2. Destructive Test Safety Guard (`tests/safety/test_destructive_guard.py`)

Any test or script that resets data, truncates tables, or purges broker/TSDB state MUST call `check_destructive_test_db_guard(database_url, env_flag)` first, requiring:
1. `FACTORIX_ENVIRONMENT=test`
2. `FACTORIX_ENABLE_DESTRUCTIVE_TESTS=YES_I_USE_EPHEMERAL_DB`
3. Database name matches `_test`, `-test`, `_ephemeral`, `-ephemeral`, `factorix_test`, `factorix_ci`, `test_db`, or `ephemeral`.

Note: `FACTORIX_ENVIRONMENT` only accepts `development`, `test`, or `production`.

---

## 3. Pinned Infrastructure Images

| Service | Pinned Image Tag | Purpose |
|---|---|---|
| PostgreSQL | `postgres:17-alpine` | Control plane & isolated QA restore verification (`:15432`) |
| RabbitMQ | `rabbitmq:4.4-management-alpine` | Quorum Queue ingress broker (`:15673`) + management HTTP API (`:15674`) — same image as `docker-compose.yml` & CI |
| TDengine | `tdengine/tsdb:3.4.3.9` | TSDB engine + `taosadapter` REST/WebSocket (`:16041`) — same image as `docker-compose.yml` & CI |

---

## 4. Verification Runners

- **Local Python Test Runner:** `pytest` inside repo `.venv` against `postgres-test`/`:15432`, `rabbitmq-test`/`:15673` (mgmt `:15674`), and `tdengine-test`/`:16041`.
- **Browser Automation Runner:** Chromium / Playwright against built production bundle served by `factorix-test-appliance` (`http://127.0.0.1:8081`) in desktop (`1440x900`) and mobile (`390x844`) viewports.
