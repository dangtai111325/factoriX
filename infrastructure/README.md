# `infrastructure/` — đóng gói, khởi động và sao lưu appliance

Thư mục này chứa mọi thứ biến mã nguồn thành một appliance chạy được: image, entrypoint, bootstrap database,
hai công cụ sao lưu và schema PostgreSQL dùng cho lần cài sạch.

```
infrastructure/
├── docker/
│   ├── entrypoint.sh          # PID 1: chờ DB, chạy migration, chọn worker theo role, giám sát
│   ├── bootstrap_db.py        # tạo/cập nhật role ứng dụng trong PostgreSQL nhúng
│   ├── backup.sh              # dump PostgreSQL từ bên trong container (dùng trong image)
│   ├── backup_appliance.ps1   # sao lưu từng thành phần từ Windows
│   └── appliance-linux-amd64.lock  # phụ thuộc Python và hash dùng khi dựng image
└── postgres/
    └── 001_schema.sql         # schema khởi tạo cho PostgreSQL mới (trước khi Alembic tiếp quản)
```

## Image

`Dockerfile` ở repo root dựng hai tầng:

1. **web** (`node:22-bookworm-slim`): `npm ci` + `npm run build` cho `apps/web`, xuất `dist/`.
2. **runtime** (`python:3.12-slim-bookworm`) cài `postgresql-17` từ kho PGDG và các gói Python theo
   `infrastructure/docker/appliance-linux-amd64.lock` với `--require-hashes`. Cả hai image nền đều ghim
   digest. Bảng kê gói đã cài nằm trong `/usr/local/share/factorix-build/`. Nội dung trong `/opt/factorix` gồm
   `apps/center/{src,migrations,alembic.ini,pyproject.toml}`, `apps/acquisition/{src,pyproject.toml}`,
   `apps/shared/src`, `infrastructure/postgres`, năm tệp chạy trong `infrastructure/docker/`
   (`entrypoint.sh`, `backup.sh`, `bootstrap_db.py`, `provision_managed_db.py`, `serve.py`) và
   `apps/web/dist` (từ stage `web`). Test, `apps/web/src`,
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
| 4 | Schema guard sau bước kiểm tra profile/mode (không tạo/khởi động embedded PG cho `verify`): `legacy` mặc định `migrate`; `managed` mặc định `verify` (read-only, từ chối nếu lệch head) và từ chối `migrate`; `FACTORIX_SCHEMA_MODE=migrate-only` dùng migrator rồi chạy `apply-grants` và thoát trước khi serve. Bảo trì legacy có chủ đích khi phục vụ DB cũ: chỉ với `legacy` + `verify` + `FACTORIX_LEGACY_SCHEMA_HEAD=0026_archive_retention` (chấp nhận đúng một revision cố định đó, không union với head hiện tại và không áp dụng cho `managed`) |
| 5 | Sinh X.509 identity cho HTTPS `:8443` nếu `/data/tls` chưa có (`tls_identity`) |
| 6 | Tiến trình theo dõi đọc `installation_profile.role`. EDGE chạy acquisition và ingestion khi đọc được `FACTORIX_RABBITMQ_URL` và `FACTORIX_TDENGINE_DSN` trực tiếp hoặc qua `_FILE`. Thiếu cấu hình thì chờ 5 giây và thử lại. CENTER không khởi chạy hai worker này. Chỉ API HTTP bật các tác vụ nền qua `FACTORIX_RUN_BACKGROUND_WORKERS`. |
| 7 | Supervisor khởi động lại worker bị dừng sau 1, 2, 4, 8, 16 rồi 32 giây. Đặt lại về 1 giây nếu worker chạy ít nhất 60 giây. Entrypoint chờ cả hai cổng bằng `wait -n`. Nếu một listener thoát bất ngờ, nó dừng listener còn lại cùng các worker và trả mã lỗi. `TERM` và `INT` cũng kích hoạt quy trình dừng. |
| 8 | `FACTORIX_COLLECTOR_MODE` (mặc định `acquisition`) chỉ còn là cảnh báo; giá trị `edge` bị bỏ qua và worker do `installation_profile.role` quyết định |

Cổng: `8080` HTTP (API + SPA), `8443` HTTPS (cùng ứng dụng, chứng chỉ trong `/data/tls`).

Volume: `/data` — trong `docker-compose.yml` là volume tên `factorix-data` (tên đầy đủ `<project>_factorix-data`, project
`factoriX`) — giữ spool acquisition, TLS identity, LKG config; PostgreSQL nhúng nằm dưới `/data/pg`. Entrypoint còn
`chown -R postgres:postgres /data` và tạo thêm `/data/exports`.

## Phiên bản PostgreSQL cho bản đóng gói

Head của mã nguồn là `0040_output_policy`, sau `0039_integration_metrics`, `0037_output_events` và `0038_report_jobs`.
Kiểm tra head khi dựng bản đóng gói, đối chiếu với `distribution/clean-state-allowlist.json` và xác minh
trên từng node. Sau nâng cấp, kiểm tra cờ Raw từng tín hiệu và chế độ truyền đã chọn của từng peer.
Hai chỉ mục riêng cho lease hết hạn và receipt giúp giới hạn phần hàng đợi phải quét.
Không đổi tay `alembic_version` để vượt kiểm tra khởi động.

## `postgres/001_schema.sql` và `002_managed_roles.sql`

`001_schema.sql` là schema tối thiểu cho một PostgreSQL trống (tenants, sites, resource tree, signal definitions, ...).
Chỉ dùng khi dựng database mới bằng tay; Alembic (`apps/center/migrations`) mới là nguồn sự thật cho schema hiện tại.

`002_managed_roles.sql` là SQL idempotent cấp role least-privilege cho managed/external PostgreSQL: `factorix_owner`
(NOLOGIN, sở hữu DB/schema), `factorix_migrator` (LOGIN chỉ dùng cho migration one-shot, kế thừa owner),
`factorix_app` (LOGIN runtime chỉ có CONNECT/USAGE + baseline SELECT, không CREATE/owner) và `factorix_explorer_ro`.
`003_managed_grants.sql` chạy **sau** `alembic upgrade head` bằng migrator: cấp đúng ma trận INSERT/UPDATE/DELETE
theo bảng cho runtime (audit_events chỉ SELECT/INSERT; alembic_version chỉ SELECT; observations không UPDATE), tạo
function owner `SECURITY DEFINER` giới hạn cho prune audit noise, reset default privileges về chỉ SELECT và tạo trước
partition `observations` từ tháng trước đến +12 tháng (runtime managed không tự DDL; thiếu partition fail closed).
Helper `docker/provision_managed_db.py` nạp mật khẩu từ biến môi trường hoặc `*_FILE` (không đưa vào argv/log) và
chạy SQL qua stdin: lệnh `provision` dùng admin/bootstrap credentials, lệnh `apply-grants` dùng migration credentials.
Trình tự managed qua Bootstrap (`factorixctl` installer hoặc resume đúng operation cài đặt chưa hoàn tất): sau khi PostgreSQL healthy,
chạy one-shot `provision` (env-from-file của `installation.env`, container `--rm`), one-shot `migrate-only` bằng migrator, verify
head bằng runtime app login, rồi mới chạy container app runtime (không nhận admin/migrator credentials). `start`/`restart`/`repair`
thường chỉ chạy verify schema read-only và từ chối khởi động khi lệch head; muốn nâng schema phải chạy one-shot migration tường minh.
Lệnh bảo trì thủ công (khi cần repair/explicit): `docker compose ... --env-file installation.env run --rm --no-deps --env-from-file installation.env -e POSTGRES_HOST=postgres --entrypoint python app /opt/factorix/infrastructure/docker/provision_managed_db.py provision`; one-shot migration dùng `-e FACTORIX_SCHEMA_MODE=migrate-only` trên service `app` và tự gọi `apply-grants`.
`bootstrap_db.py` vẫn giữ đường embedded dev fallback.

## Secret đầu vào `*_FILE`

Các biến nhạy cảm (`FACTORIX_DATABASE_URL`, `FACTORIX_DATA_KEY`, `FACTORIX_BOOTSTRAP_TOKEN`,
`FACTORIX_RABBITMQ_URL`, `FACTORIX_TDENGINE_DSN`, `FACTORIX_SMTP_PASSWORD`, ... và các biến mật khẩu của role) nhận
thêm `<TÊN>_FILE` trỏ tới file secret; khoảng trắng bao quanh được cắt, file thiếu/rỗng/ký tự điều khiển hoặc xung
đột với biến trực tiếp sẽ fail closed. DSN có thể ghép từ `<PREFIX>_USER/HOST/PORT/NAME` và
`<PREFIX>_PASSWORD_FILE`. Loader dùng chung: `apps/shared/src/factorix_core/secret_files.py`.

## Hai công cụ sao lưu

### `docker/backup.sh` — trong container

Dump PostgreSQL ra một file: có `FACTORIX_DATABASE_URL` thì dump theo DSN đó, không có thì dump DB nhúng tên `factorix`
qua `su postgres`. Đường dẫn mặc định của script là `/tmp/factorix-backup.dump`:

```bash
docker exec factorix-appliance /opt/factorix/infrastructure/docker/backup.sh /tmp/factorix-backup.dump
```

### `docker/backup_appliance.ps1` — sao lưu từng thành phần từ Windows

Các bản sao được chụp ở những thời điểm khác nhau. Chọn thư mục riêng đã mã hóa ngoài Git và ngoài
các volume nguồn, vì bộ sao lưu có thể chứa khóa riêng TLS. Cất riêng khóa dữ liệu.
Ví dụ sau dùng tên container mặc định. Kiểm tra đúng project, tên container và database trước khi chạy.

```powershell
powershell -ExecutionPolicy Bypass -File .\infrastructure\docker\backup_appliance.ps1 `
  -BackupRoot "C:\FactoriX-Backups" -KeepCount 7
```

| Tầng | Nội dung |
|---|---|
| 1 | PostgreSQL ngoài hoặc nhúng, kiểm tra tệp `pg_dump -Fc` bằng `pg_restore --list`. Nếu thiếu container mặc định `factorix-postgres`, script chuyển sang chế độ nhúng. |
| 2 | TDengine dùng `taosdump`. Mỗi thư mục database phải có `db.sql` và `backup_complete.flag`. Đối chiếu danh sách với inventory của nguồn. |
| 3 | Acquisition có `spool_status.json`, bản sao SQLite online nếu spool tồn tại và tệp LKG đầu tiên tìm thấy. Mẫu chỉ ở RAM không nằm trong bộ sao lưu. |
| 4 | TLS gồm `server.crt`, `server.key` và `fingerprint.sha256`. Nếu thư mục TLS nguồn vắng mặt, script ghi `MISSING.txt`. |
| 5 | Thư mục hoàn tất có `SHA256SUMS.txt` và `COMPLETE.json`. Xoay vòng theo `-KeepCount` trong cùng bản cài và giữ lại các thư mục có `KEEP`. |

`COMPLETE.json` ghi `coordinated_restore=false`. Cần diễn tập khôi phục tách biệt trước khi dùng cho
nâng cấp hoặc reset. Xem [quy trình sao lưu, kiểm tra và khôi phục](../docs/README.md#backup-verification-restore--migration-rollback-runbook).

## Biến môi trường

- Mẫu đầy đủ: `.env.example` (production) và `.env.test.example` (stack test tích hợp).
- `.env` thật **không** được commit (`.gitignore` chặn `.env` và `.env.*`, chỉ mở cho hai file mẫu).
- Không log DSN vì chứa mật khẩu; `entrypoint.sh` chỉ in `host:port/database`.

## Liên quan

- Kiến trúc và hợp đồng: [`docs/README.md`](../docs/README.md)
- Bố cục mã nguồn: [`apps/README.md`](../apps/README.md)
- Kiểm thử và stack test: [`tests/README.md`](../tests/README.md)

### Managed runtime secret file mounts (packaged installers)

Các bản cài mới dùng `FX_APP_SECRET_FILES=1` trong `installation.env`: năm credential runtime của app (`FACTORIX_DATABASE_URL`, `FACTORIX_RABBITMQ_URL`, `FACTORIX_TDENGINE_DSN`, `FACTORIX_DATA_KEY`, `FACTORIX_BOOTSTRAP_TOKEN`) được ghi thành file owner-only dưới `<instance>/runtime-secrets/` và mount read-only tại `/run/secrets/<name>` trong Compose template đóng gói. App đọc qua các biến `*_FILE`; file `installation.env` vẫn là bản ghi custody owner-only chứa credential admin/migrator cho maintenance one-shot và setup code. Lifecycle kiểm tra đúng năm file, quyền, containment và nội dung trước start/verify/repair; uninstall có `delete-data` chỉ xóa các file cố định này khi marker bật, giữ lại mục lạ. Instance cũ không có marker giữ nguyên cấu hình cũ; đây chưa phải non-root runtime hoặc thay đổi credential/quyền engine.

Với instance có marker, hai one-shot `provision` và `migrate-only` nhận một file env tạm `0700`/`0600` dưới instance root, chỉ chứa allowlist: provision nhận đúng các biến PostgreSQL bootstrap/role cần thiết; migration chỉ nhận `FACTORIX_MIGRATION_DATABASE_URL`. File được xóa sau khi job kết thúc; nếu tiến trình host dừng đột ngột, artifact `.factorix-maintenance-*` còn lại trong thư mục registry owner-only và không bị quét xóa mù. Compose vẫn gắn runtime secrets read-only vào service `app`, nên one-shot chạy service này cũng thừa hưởng các mount đó dù env không chứa direct secret; việc tách hoàn toàn runtime mount khỏi transient job chưa thuộc phạm vi thay đổi này.
