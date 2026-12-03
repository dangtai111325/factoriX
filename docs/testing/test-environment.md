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

### Docker subnet rules (must not collide with the plant LAN)

The OT LAN in this lab is `192.168.2.0/24` and the host is `192.168.2.201`. A Docker network whose
subnet *contains* that range silently steals container traffic: the packet is routed into the bridge
instead of the default gateway, so every container connection to `pc03` times out while the host
itself still reaches it. This happened on 2026-12-03 with a hand-made `192.168.0.0/20` network: all
five PC03 connections went `DEGRADED/NETWORK` at the exact minute that network was created.

Rules:
- Never create a Docker network on `192.168.0.0/16` while testing against a real plant.
- Keep test networks inside the Docker defaults (`172.17.0.0/16` … `172.31.0.0/16`).
- Diagnose from inside the VM, not from the host: `docker run --rm --network host <image> cat /proc/net/route`
  and delete any route that covers the plant LAN.

### Local test runs behind a system HTTP proxy

This host has `HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:56859` and an empty `NO_PROXY`, which makes
loopback HTTP calls (e.g. the RabbitMQ management probe in the integration suite) return `400`
`Direct IP access is not allowed`. Run local tests with:

```powershell
$env:NO_PROXY="127.0.0.1,localhost"; $env:HTTP_PROXY=""; $env:HTTPS_PROXY=""
```

This is a host setting; it must not be "fixed" by weakening the test or the appliance's proxy checks.

### Integration runs must export `PYTHONPATH`

Several Edge Review tests spawn a **child Python process** (abrupt-exit recovery, worker restart).
That child inherits the environment, but not the parent's `sys.path`, so without `PYTHONPATH` it dies
with `ModuleNotFoundError: No module named 'factorix'` and the test reports the misleading
`Failed: Worker exited before becoming ready`. Export the source roots before running:

```powershell
$env:PYTHONPATH=".;apps/center/src;apps/acquisition/src;apps/shared/src"
```

Confirmed on 2026-12-03: the two `test_real_subprocess_abrupt_exit_recovery_r01` variants failed with
that message and passed unchanged (`2 passed in 63.50s`) once `PYTHONPATH` was exported.

### Integration runs must also override `.env`

`apps/center/tests/integration/conftest.py` seeds defaults with `os.environ.setdefault`, so values
already present — including the production `.env` — win. Point every URL at the isolated stack
explicitly (`FACTORIX_DATABASE_URL`, `FACTORIX_RABBITMQ_URL`, `FACTORIX_RABBITMQ_MGMT_URL`,
`FACTORIX_TDENGINE_DSN`) or the production-target guard refuses the run with
`FACTORIX_RABBITMQ_MGMT_URL points at the production host 'factorix-rabbitmq'`.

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
