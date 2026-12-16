# FactoriX Demo V1 — build, cài và phát hành bộ cài

Demo V1.0.0 dùng bộ cài online x64 cho Linux và Windows, không hỗ trợ OTA. Source private, bản cài tách khỏi stack phát triển `8080`. Không cài ZIP đè lên stack phát triển, không dùng ZIP để chuyển dữ liệu thật sang máy demo. Xem [backlog thương mại hóa](../../COMMERCIALIZATION_BACKLOG.md) và [runbook OTA tạm dừng](ota-release.md) để nối tiếp sau demo.

## 1. Chuẩn bị máy build và laptop một lần

- VPS là checkout chuẩn `/srv/dangtai/iiot-platform/repo`; `ssh -o BatchMode=yes -o StrictHostKeyChecking=yes vps` phải hoạt động từ laptop. Không bỏ xác minh host key. Builder dùng Docker Engine/Buildx và Compose trên VPS, với dung lượng trống theo preflight. Docker Desktop không được dùng thay Docker VPS cho build.
- Windows dùng Python native trong `%LOCALAPPDATA%\FactoriXRelease\python\Scripts\python.exe` và snapshot đã xác minh của runtime `tools/release/`, `.vscode/tasks.json` cùng payload contract cần thiết, tải từ `git archive` của repo VPS. Mở `FactoriX-Build-Installer.code-workspace` trong thư mục snapshot bằng **VS Code local**, không mở bản mirror source local. Giữ thông tin SHA của snapshot trong hồ sơ bàn giao. Nếu hợp đồng gọi CLI đổi thì tạo snapshot từ SHA mới, không sửa bằng tay thư mục tool. Build ứng dụng thường không cần refresh launcher: phần đóng gói VPS lấy source đã chọn, không build source từ snapshot Windows.
- Không cần khóa ký, PAT GHCR, TUF hoặc Pages để build/verify. Chạy Docker Desktop trên laptop (Linux containers) khi cài/kiểm thử artifact, không phải khi build VPS.

## 2. Build và kiểm tra

1. Phát triển, commit và kiểm thử theo [workflow mặc định](../rules/workflow.md) trên VPS. Chọn SemVer **chưa dùng**, bảo đảm worktree nguồn đúng. `HEAD` là HEAD VPS lúc bắt đầu; có thể chọn SHA đầy đủ (40 hex), trường hợp release chính thức là SHA đã merge lên default. Script từ chối cùng version khác SHA; không đổi bytes của bản đã inventory/phát hành.
2. Từ VS Code local: **Tasks: Run Task → FactoriX: Build Installer** → nhập ref và version. Build frontend/backend và cả hai launcher từ cùng source, tạo gói online, chạy nghiệm thu Linux, tải gói về laptop và kiểm phiên bản, SHA, checksum/report trước khi xuất. Task tương đương từ terminal Windows, trong thư mục snapshot:

   ```powershell
   $python = Join-Path $env:LOCALAPPDATA 'FactoriXRelease\python\Scripts\python.exe'
   & $python -B -E -s -m tools.release.owner build --ref HEAD --version 1.0.1
   ```

   `--export-dir` nhận thư mục tuyệt đối khác để thử, nếu bỏ qua xuất vào `Desktop\FactoriX\releases`. VS Code Remote-SSH hoặc `python3 -B -m tools.release build --ref HEAD --version 1.0.1 --platform linux/amd64 --package online` chỉ tạo bản chuẩn trên VPS; không tự xuất về laptop nếu không gọi owner launcher từ Windows.
3. Mỗi version có hai tên `FactoriX-IIoT-Platform-<version>-windows-x64.zip` và `FactoriX-IIoT-Platform-<version>-linux-x64.zip`, mỗi tên có `.sha256`, thêm `-build.json` và `-install.md`. Hai ZIP là hai bản sao độc lập **cùng bytes** của gói chuẩn có cả Windows EXE và Linux launcher; giống SHA-256 là đúng. Không giải nén rồi đóng ZIP lại. `build.json` ghi SHA commit, version, launcher và kích thước; báo cáo build giữ tại `%LOCALAPPDATA%\FactoriXRelease-work\receipts`, stdout/stderr build ở thư mục `logs` cùng cha. Bản qualified trên VPS nằm ở `/srv/dangtai/iiot-platform/releases/qualified/<version>/`, ngoài Git.
4. **FactoriX: Verify Installer** kiểm manifest và toàn bộ nội dung. Có thể tự đối chiếu SHA-256 bằng `Get-FileHash -Algorithm SHA256` hoặc `sha256sum -c` với tệp đi kèm lấy từ nguồn đã tin cậy. Checksum không thay Authenticode hoặc chữ ký OTA. Build đạt không có nghĩa Windows runtime/GUI đã đạt.
5. Nghiệm thu native Windows bằng `python -B -E -s -m tools.release.owner accept-windows --version 1.0.1` (dùng Python native đã cấu hình, trên chính laptop). Biên nhận `windows-installer-only-<version>.json` ghi SHA ZIP/source/report và gate đạt, không đưa vào inventory ký OTA. Liên kết bằng chứng GUI riêng: first-run, login, Overview, tạo/đọc/lưu dữ liệu mẫu và giữ sau restart. Báo cáo Linux/Windows phải trùng source và ZIP; không được định nghĩa PASS nếu một lượt cài bình thường cần giải phóng Agent thủ công. Ghi rõ dependency pull hay cache đúng digest. Không xóa cache dùng chung để giả lập máy sạch.

## 3. Cài đặt trên máy đích

- Linux x86-64: Docker Engine + Compose v2; Windows x64: Docker Desktop đang chạy Linux containers. Dùng máy có cấu hình/dung lượng đáp ứng preflight. Nếu IT chặn EXE chưa ký, làm việc với IT, không vô hiệu hóa bảo vệ. Nếu Docker Desktop yêu cầu chia sẻ file bind, cho phép đúng thư mục managed mà installer chỉ, không cấp cả ổ hay thư mục secrets ngoài scope. Bật phần mềm Docker và mạng tải dependency trước khi cài.
- Đối chiếu SHA, giải nén **toàn bộ** gói vào thư mục ghi được. Chạy `Setup-Windows.exe` hoặc `bash setup-linux.sh`. Xem preflight, chọn local-only và cổng không xung đột, đọc notices, xác nhận Install. PostgreSQL `17.11-alpine`, RabbitMQ `4.4.0-management-alpine` và TDengine `3.4.3.9` lấy từ nguồn chính thức theo digest; ZIP chỉ mang FactoriX, không redistrib vendor. Cần tuân thủ điều khoản áp dụng; notices không phải phép thương mại.
- Installer khởi tạo bốn dịch vụ trong một Compose project độc lập, credential theo instance, migration/verify schema tự chạy. Ba dịch vụ dữ liệu không mở cổng host. Trong Setup hoặc FactoriX Manager, chọn đúng instance và bấm **Continue setup**. Chọn EDGE/CENTER, đặt mật khẩu hoặc dùng **Generate strong password** rồi lưu mật khẩu an toàn trước khi tạo tài khoản. Không cần nhập Setup code. Chứng thực tạm do Manager cấp chỉ dùng cho bước thiết lập; dùng local-only hoặc HTTPS đã xác minh, không dùng HTTP LAN để tạo admin.
- Nếu thất bại, xem bước và chẩn đoán trong Setup/Manager và nhật ký `installations/<uuid>/journal.json` trong thư mục quản lý FactoriX rồi dùng Retry/Resume với đúng ZIP. Commands Manager có `doctor`, `restart`, `repair`; mặc định gỡ runtime giữ dữ liệu và không được coi là xóa an toàn. Không chạy prune hoặc xóa volume để chữa lỗi. Xem [Wiki cài đặt](../../wiki/README.md#online-install) và [recovery](recovery.md) với lỗi có dữ liệu cần giữ.

## 4. Source và phát hành

- Push/PR vào default source riêng theo yêu cầu công việc, giữ kiểm tra CI. Chỉ build artifact chính thức từ SHA merge đã xác minh; kiểm chính ZIP có hai tên trên Linux và laptop Windows. Không đụng stack dev từ installer. Thực hiện deploy app-only `8080` theo [runbook](feature-delivery.md) và hướng dẫn deployment trên VPS, có recovery point trước migration cần thiết; account/cấu hình/data/volume được giữ.
- Release installer-only dùng repo phân phối đã duyệt, **không** dùng task Publish Release OTA hay push image GHCR/Pages/TUF. Kiểm nội dung an toàn, không có bí mật/dữ liệu thật, ghi nhãn internal demo (không commercial-certified, chưa hỗ trợ OTA). Công khai chỉ sau xác nhận quyền/visibility cho exact tag, commit và SHA ZIP. Đối chiếu tải từ nguồn phân phối với checksum đã nghiệm thu; nếu trùng bytes, không cài lại chỉ vì đã upload.
- OTA source, Agent, metadata/publisher và fixture giữ lại. Media demo `capabilities.ota=false`, không có secret/IPC Agent, UI báo không có OTA. Bộ cài không cần token staging, key ceremony, channel, metadata hoặc registry upload. Đừng bật OTA chỉ bằng thay pin; dùng backlog để khôi phục đủ chuỗi permission, signing và nghiệm thu.
