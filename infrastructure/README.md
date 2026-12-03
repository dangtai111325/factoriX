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
2. **runtime** (`python:3.12-slim-bookworm`): cài `infrastructure/docker/requirements.txt`, copy
   `apps/center`, `apps/acquisition`, `apps/shared`, `infrastructure/`, `apps/web/dist` vào `/opt/factorix`.
   Chuẩn hoá CRLF→LF và `chmod +x` cho `entrypoint.sh`, `backup.sh`.

Biến build/runtime quan trọng: `FACTORIX_WEB_DIST=/opt/factorix/apps/web/dist`, `FACTORIX_DATA_DIR=/data`.

## `entrypoint.sh` — trình tự khởi động

| Bước | Hành vi |
|---|---|
| 1 | Chọn PostgreSQL **ngoài** (`FACTORIX_DATABASE_URL` trỏ tới host khác `127.0.0.1`) hoặc **nhúng** (khởi tạo `initdb` trong `$PGDATA` nếu chưa có) |
| 2 | Với DB nhúng: sửa `postgresql.conf` để `synchronous_commit = on` (khôi phục cấu hình do image cũ đặt `off`) và áp dụng tuning throughput |
| 3 | `bootstrap_db.py`: tạo/cập nhật role ứng dụng, **không in mật khẩu** |
| 4 | `alembic upgrade head` — migration là điều kiện tiên quyết để phục vụ |
| 5 | Sinh X.509 identity cho HTTPS `:8443` nếu `/data/tls` chưa có (`tls_identity`) |
| 6 | Đọc `installation_profile.role` và chỉ bật worker thuộc role: **EDGE** → acquisition + ingestion; **CENTER** → tắt thu thập OT tại chỗ; cả hai → API/WebSocket/replication |
| 7 | Chạy supervisor: mỗi tiến trình con được restart với backoff (tối đa 30 s), log rõ mã thoát |
| 8 | `FACTORIX_COLLECTOR_MODE=edge` chỉ còn là cảnh báo deprecated và bị bỏ qua |

Cổng: `8080` HTTP (API + SPA), `8443` HTTPS (cùng ứng dụng, chứng chỉ trong `/data/tls`).

Volume: `/data` (`factorix_factorix-data`) giữ spool acquisition, TLS identity, LKG config; dữ liệu PostgreSQL nhúng
nằm dưới `/data/pg` khi không dùng container database riêng.

## `postgres/001_schema.sql`

Schema tối thiểu cho một PostgreSQL trống (tenants, sites, resource tree, signal definitions, ...). Chỉ dùng khi
dựng database mới bằng tay; Alembic (`apps/center/migrations`) mới là nguồn sự thật cho schema hiện tại và sẽ nâng
lên head `0024_catalog_revision_allocator`.

## Hai công cụ sao lưu

### `docker/backup.sh` — trong container

Dump PostgreSQL ra một file (tự nhận biết `FACTORIX_DATABASE_URL` ngoài hay DB nhúng):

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
