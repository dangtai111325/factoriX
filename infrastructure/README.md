# `infrastructure/` — đóng gói, khởi động và sao lưu appliance

Thư mục này chứa mọi thứ biến mã nguồn thành một appliance chạy được: image, entrypoint, bootstrap database,
hai công cụ sao lưu và schema PostgreSQL dùng cho lần cài sạch.

```
infrastructure/
├── docker/
│   ├── entrypoint.sh          # PID 1: chờ DB, chạy migration, chọn worker theo role, giám sát
│   ├── bootstrap_db.py        # tạo/cập nhật role ứng dụng trong PostgreSQL nhúng
│   ├── backup.sh              # dump PostgreSQL từ bên trong container (dùng trong image)
│   ├── backup_appliance.ps1   # backup toàn appliance từ host Windows (5 tầng + manifest)
│   └── requirements.txt       # phụ thuộc Python của image (ghim phiên bản)
└── postgres/
    └── 001_schema.sql         # schema khởi tạo cho PostgreSQL mới (trước khi Alembic tiếp quản)
```

## Image

`Dockerfile` ở repo root dựng hai tầng:

1. **web** (`node:22-bookworm-slim`): `npm ci` + `npm run build` cho `apps/web`, xuất `dist/`.
2. **runtime** (`python:3.12-slim-bookworm`): cài `postgresql-17` từ kho PGDG (cho DB nhúng) và
   `infrastructure/docker/requirements.txt`, rồi copy **chỉ** đường dẫn cần thiết vào `/opt/factorix`:
   `apps/center/{src,migrations,alembic.ini,pyproject.toml}`, `apps/acquisition/{src,pyproject.toml}`,
   `apps/shared/src`, `infrastructure/{postgres,docker}`, `apps/web/dist` (từ stage `web`). Test, `apps/web/src`,
   `docs/` **không** vào image. Chuẩn hoá CRLF→LF và `chmod +x` cho `entrypoint.sh`, `backup.sh`.

Biến ghim trong image: `PYTHONPATH=/opt/factorix/apps/{center,acquisition,shared}/src`,
`FACTORIX_WEB_DIST=/opt/factorix/apps/web/dist`, `FACTORIX_DATA_DIR=/data`,
`FACTORIX_ACQUISITION_DIR=/data/acquisition`,
`FACTORIX_SCHEMA_SQL=…/infrastructure/postgres/001_schema.sql`, `FACTORIX_COLLECTOR_MODE=acquisition`,
`FACTORIX_APPLIANCE=true`. Kèm `EXPOSE 8080 8443`, `VOLUME ["/data"]` và `PATH` mở đầu bằng
`/usr/lib/postgresql/17/bin`.

## `entrypoint.sh` — trình tự khởi động

| Bước | Hành vi |
|---|---|
| 1 | Chọn PostgreSQL **ngoài** (URL trỏ host khác `127.0.0.1`) hoặc **nhúng** (URL trống / `127.0.0.1`): `initdb` trong `/data/pg` nếu chưa có, `listen_addresses = '127.0.0.1'` |
| 2 | DB nhúng: ép `synchronous_commit = on`, thêm khối tuning (`shared_buffers`, `work_mem`, `max_wal_size`, …) nếu chưa có, rồi `pg_ctl start` |
| 3 | Với DB nhúng: `bootstrap_db.py` tạo/cập nhật role ứng dụng **và** tạo database nếu thiếu, **không in mật khẩu** |
| 4 | `alembic upgrade head` — migration là điều kiện tiên quyết để phục vụ |
| 5 | Sinh X.509 identity cho HTTPS `:8443` nếu `/data/tls` chưa có (`tls_identity`) |
| 6 | Đọc `installation_profile.role`: **EDGE** → acquisition + ingestion (thiếu `FACTORIX_RABBITMQ_URL`/`FACTORIX_TDENGINE_DSN` thì từ chối khởi động); **CENTER** → tắt thu thập OT tại chỗ. API `:8080` bật background workers, HTTPS `:8443` tắt (`FACTORIX_RUN_BACKGROUND_WORKERS`) |
| 7 | Supervisor chỉ cho worker của role: backoff nhân đôi tới 30 s, reset khi sống ≥ 60 s. uvicorn `:8080`/`:8443` không được supervise — entrypoint `wait` PID `:8080` rồi dừng cả stack khi `TERM`/`INT` |
| 8 | `FACTORIX_COLLECTOR_MODE` (mặc định `acquisition`) chỉ còn là cảnh báo; giá trị `edge` bị bỏ qua và worker do `installation_profile.role` quyết định |

Cổng: `8080` HTTP (API + SPA), `8443` HTTPS (cùng ứng dụng, chứng chỉ trong `/data/tls`).

Volume: `/data` — trong `docker-compose.yml` là volume tên `factorix-data` (tên đầy đủ `<project>_factorix-data`, project
`factoriX`) — giữ spool acquisition, TLS identity, LKG config; PostgreSQL nhúng nằm dưới `/data/pg`. Entrypoint còn
`chown -R postgres:postgres /data` và tạo thêm `/data/exports`.

## `postgres/001_schema.sql`

Schema tối thiểu cho một PostgreSQL trống (tenants, sites, resource tree, signal definitions, ...). Chỉ dùng khi
dựng database mới bằng tay; Alembic (`apps/center/migrations`) mới là nguồn sự thật cho schema hiện tại và sẽ nâng
lên head `0024_catalog_revision_allocator`.

## Hai công cụ sao lưu

### `docker/backup.sh` — trong container

Dump PostgreSQL ra một file: có `FACTORIX_DATABASE_URL` thì dump theo DSN đó, không có thì dump DB nhúng tên `factorix`
qua `su postgres`. Đường dẫn mặc định của script là `/tmp/factorix-backup.dump`:

```bash
docker exec factorix-appliance /opt/factorix/infrastructure/docker/backup.sh /tmp/factorix-backup.dump
```

### `docker/backup_appliance.ps1` — từ host, đầy đủ 5 tầng

```powershell
powershell -ExecutionPolicy Bypass -File .\infrastructure\docker\backup_appliance.ps1 `
  -BackupRoot "C:\FactoriX-Backups" -KeepCount 7
```

| Tầng | Nội dung |
|---|---|
| 1 | `pg_dump -Fc` — container PostgreSQL ngoài, hoặc server nhúng qua `su postgres` + `/usr/lib/postgresql/17/bin/pg_dump` |
| 2 | `taosdump` toàn bộ database người dùng của TDengine (`fx_t_*`) |
| 3 | `lkg-config.json` + `spool_status.json` + bản sao `spool.sqlite` **nhất quán giao dịch** (SQLite online backup) |
| 4 | `/data/tls` (certificate, key, `fingerprint.sha256`) hoặc `MISSING.txt` nếu chưa bật TLS |
| 5 | `SHA256SUMS.txt` cho toàn bộ thư mục + retention `-KeepCount` |

Quy trình khôi phục, kiểm tra fingerprint TLS và kiểm tra backlog spool sau restore: `docs/README.md` Phần IV
(*Backup, Verification, Restore & Migration Rollback*).

## Biến môi trường

- Mẫu đầy đủ: `.env.example` (production) và `.env.test.example` (stack test tích hợp).
- `.env` thật **không** được commit (`.gitignore` chặn `.env` và `.env.*`, chỉ mở cho hai file mẫu).
- Không log DSN vì chứa mật khẩu; `entrypoint.sh` chỉ in `host:port/database`.

## Liên quan

- Kiến trúc và hợp đồng: [`docs/README.md`](../docs/README.md)
- Bố cục mã nguồn: [`apps/README.md`](../apps/README.md)
- Kiểm thử và stack test: [`tests/README.md`](../tests/README.md)
