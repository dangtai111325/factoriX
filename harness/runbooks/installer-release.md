# FactoriX Demo V1 — build, cài và phát hành bộ cài

Dòng bộ cài online có Agent hỗ trợ OTA trên Linux và Windows x64. Đối chiếu SHA-256, mã commit và `capabilities.ota` trong manifest. Bộ cài cũ cùng số phiên bản (`ef5e46b`, SHA-256 `882a020ea551d781ac83590ff40c0482cf0622cfd35bcabb515078d6942f0020`) không có Agent. Giữ đúng ZIP cũ nếu cần Repair. Dùng [runbook OTA](ota-release.md) để phân phối, theo dõi hạn ký và phục hồi.

## 1. Chuẩn bị máy build và laptop một lần

- VPS là checkout chuẩn `/srv/dangtai/iiot-platform/repo`; `ssh -o BatchMode=yes -o StrictHostKeyChecking=yes vps` phải hoạt động từ laptop. Không bỏ xác minh host key. Builder dùng Docker Engine/Buildx và Compose trên VPS, với dung lượng trống theo preflight. Docker Desktop không được dùng thay Docker VPS cho build.
- Windows dùng Python native trong `%LOCALAPPDATA%\FactoriXRelease\python\Scripts\python.exe` và snapshot đã xác minh của runtime `tools/release/`, `.vscode/tasks.json` cùng payload contract cần thiết, tải từ `git archive` của repo VPS. Mở `FactoriX-Build-Installer.code-workspace` trong thư mục snapshot bằng **VS Code local**, không mở bản mirror source local. Giữ thông tin SHA của snapshot trong hồ sơ bàn giao. Nếu hợp đồng gọi CLI đổi thì tạo snapshot từ SHA mới, không sửa bằng tay thư mục tool. Build ứng dụng thường không cần refresh launcher: phần đóng gói VPS lấy source đã chọn, không build source từ snapshot Windows.
- Không cần khóa ký, PAT GHCR, TUF hoặc Pages để build/verify. Chạy Docker Desktop trên laptop (Linux containers) khi cài/kiểm thử artifact, không phải khi build VPS.

### Khi Windows dừng ở StartingDatabases

Nếu Docker đã tạo container nhưng chưa có sự kiện start, đối chiếu thời gian và trạng thái theo đúng project. Xác minh Docker có chạy được một container tối giản, không mạng, từ image có sẵn trước khi quy lỗi cho database. Không tăng timeout hay xóa volume để bỏ qua lỗi. Khi Windows cho phép gán Job Object, launcher hủy cả CLI và tiến trình Compose con cùng nhóm nếu quá hạn. Thao tác phía daemon có thể còn tiếp diễn. Đối chiếu journal và tài nguyên thực trước khi tiếp tục. Chỉ khởi động lại Docker sau khi đánh giá tác động tới các ứng dụng khác.

## 2. Build và kiểm tra

Bản nguồn v1.1.0 dùng Alembic head `0040_output_policy`. Đối chiếu head với `infrastructure/distribution/clean-state-allowlist.json` và `release/manifest.json`. Kiểm tra các phiên bản package và lockfile trong `tests/distribution/test_distribution_contracts.py`. CI kiểm hai launcher trên cùng nguồn bằng `apps/bootstrap/Dockerfile.builder`. Kết quả build launcher và kiểm thử Windows ACL bằng fixture là bằng chứng kỹ thuật riêng, chưa đủ điều kiện nghiệm thu bộ cài trên hai hệ điều hành.

Bộ cài mới cần được kiểm trên instance trống. Với instance cũ có schema khác, lập kế hoạch migration và kiểm thử restore riêng trước khi cập nhật. Giữ bản ZIP gốc để Repair hoặc Resume.

1. Phát triển, commit và kiểm thử theo [workflow mặc định](../rules/workflow.md) trên VPS. Chọn SemVer **chưa dùng**, bảo đảm worktree nguồn đúng. `HEAD` là HEAD VPS lúc bắt đầu; có thể chọn SHA đầy đủ (40 hex), trường hợp release chính thức là SHA đã merge lên default. Luồng thường từ chối cùng phiên bản khác SHA; chỉ luồng rebuild tường minh bên dưới mới thay được gói qualified tại VPS.
2. Từ VS Code local: **Tasks: Run Task → FactoriX: Build Installer** → nhập ref và version. Build frontend/backend và cả hai launcher từ cùng source, tạo gói online, chạy nghiệm thu Linux, tải gói về laptop và kiểm phiên bản, SHA, checksum/report trước khi xuất. Task tương đương từ terminal Windows, trong thư mục snapshot:

   ```powershell
   $python = Join-Path $env:LOCALAPPDATA 'FactoriXRelease\python\Scripts\python.exe'
   & $python -B -E -s -m tools.release.owner build --ref HEAD --version 1.1.0
   ```

   `--export-dir` nhận thư mục tuyệt đối khác để thử, nếu bỏ qua xuất vào `Desktop\FactoriX\releases`. VS Code Remote-SSH hoặc `python3 -B -m tools.release build --ref HEAD --version 1.1.0 --platform linux/amd64 --package online` chỉ tạo bản chuẩn trên VPS; không tự xuất về laptop nếu không gọi owner launcher từ Windows.
3. Mỗi version có hai tên `FactoriX-IIoT-Platform-<version>-windows-x64.zip` và `FactoriX-IIoT-Platform-<version>-linux-x64.zip`, mỗi tên có `.sha256`, thêm `-build.json` và `-install.md`. Hai ZIP là hai bản sao độc lập **cùng bytes** của gói chuẩn có cả Windows EXE và Linux launcher; giống SHA-256 là đúng. Không giải nén rồi đóng ZIP lại. `build.json` ghi SHA commit, version, launcher và kích thước; báo cáo build giữ tại `%LOCALAPPDATA%\FactoriXRelease-work\receipts`, stdout/stderr build ở thư mục `logs` cùng cha. Bản qualified trên VPS nằm ở `/srv/dangtai/iiot-platform/releases/qualified/<version>/`, ngoài Git.
4. **FactoriX: Verify Installer** kiểm manifest và toàn bộ nội dung. Có thể tự đối chiếu SHA-256 bằng `Get-FileHash -Algorithm SHA256` hoặc `sha256sum -c` với tệp đi kèm lấy từ nguồn đã tin cậy. Checksum không thay Authenticode hoặc chữ ký OTA. Build đạt không có nghĩa Windows runtime/GUI đã đạt.
5. **Linux** chạy nghiệm thu tự động trên đúng ZIP. Kiểm từng gate trong `acceptance-report.json`. Không triển khai ứng dụng khác cùng lúc vì quá trình này đối chiếu danh sách tài nguyên Docker trước và sau.
6. **Windows** chạy `python -B -m tools.release.owner accept-windows --profile demo --version <version> --remote-root <output-root>` từ snapshot đã xác minh với Docker Desktop. Kiểm biên bản đã nhập trên VPS cho đúng SHA. Thử riêng thao tác đồ họa và kiểm tra tài khoản sau khi thiết lập.

### Rebuild cùng phiên bản, chỉ dành cho gói online không OTA

- Xác minh ZIP qualified hiện tại và SHA-256 trước; chạy lại lệnh build trên VPS với `--rebuild-from-sha256` và SHA đầy đủ của ZIP đó. Trên launcher Windows truyền cùng tùy chọn và một `--export-dir` mới. Gói đã ghim, dùng OTA hoặc đã phân phối qua kênh bị từ chối; không dùng `--skip-acceptance`.
- Builder cấp build ID và alias image riêng; phiên bản hiển thị không đổi. ZIP mới chỉ trở thành bản qualified khi nghiệm thu Linux đạt, manifest và checksum khớp. Nếu thất bại, không đổi bản qualified cũ. Bản được thay lưu tạm dưới `reports/superseded`; dọn ZIP cũ chỉ sau khi đối chiếu bản thay tại các nơi phân phối. Nếu quá trình chuyển bị gián đoạn, giữ nguyên tệp để đối soát SHA, không xóa dấu hiệu bảo vệ rồi chạy lại.
- Bản mới không thay được ZIP gốc cho `Repair`/`Resume` của một instance cũ. Giữ provenance và hồ sơ kiểm thử khi dọn gói cũ. Local qualification không phải phê duyệt cập nhật tag hoặc công bố.

## 3. Cài đặt trên máy đích

- Linux x86-64: Docker Engine + Compose v2; Windows x64: Docker Desktop đang chạy Linux containers. Dùng máy có cấu hình/dung lượng đáp ứng preflight. Nếu IT chặn EXE chưa ký, làm việc với IT, không vô hiệu hóa bảo vệ. Nếu Docker Desktop yêu cầu chia sẻ file bind, cho phép đúng thư mục managed mà installer chỉ, không cấp cả ổ hay thư mục secrets ngoài scope. Bật phần mềm Docker và mạng tải dependency trước khi cài.
- Đối chiếu SHA, giải nén **toàn bộ** gói vào thư mục ghi được. Chạy `Setup-Windows.exe` hoặc `bash setup-linux.sh`. Xem preflight, chọn local-only và cổng không xung đột, đọc notices, xác nhận Install. PostgreSQL `17.11-alpine`, RabbitMQ `4.4.0-management-alpine` và TDengine `3.4.3.9` lấy từ nguồn chính thức theo digest; ZIP chỉ mang FactoriX, không redistrib vendor. Cần tuân thủ điều khoản áp dụng; notices không phải phép thương mại.
- Installer khởi tạo bốn dịch vụ trong một Compose project độc lập, credential theo instance, migration/verify schema tự chạy. Ba dịch vụ dữ liệu không mở cổng host. Trong Setup hoặc FactoriX Manager, chọn đúng instance và bấm **Continue setup**. Chọn EDGE/CENTER, đặt mật khẩu hoặc dùng **Generate strong password** rồi lưu mật khẩu an toàn trước khi tạo tài khoản. Không cần nhập Setup code. Chứng thực tạm do Manager cấp chỉ dùng cho bước thiết lập; dùng local-only hoặc HTTPS đã xác minh, không dùng HTTP LAN để tạo admin.
- Nếu thất bại, xem bước và chẩn đoán trong Setup/Manager và nhật ký `installations/<uuid>/journal.json` trong thư mục quản lý FactoriX rồi dùng Retry/Resume với đúng ZIP. Commands Manager có `doctor`, `restart`, `repair`; mặc định gỡ runtime giữ dữ liệu và không được coi là xóa an toàn. Không chạy prune hoặc xóa volume để chữa lỗi. Xem [Wiki cài đặt](../../wiki/README.md#online-install) và [recovery](recovery.md) với lỗi có dữ liệu cần giữ.
- Windows startup can show several Docker Desktop file sharing requests. Approve only the current installation's `update-control`, `update-secret` and five `runtime-secrets` files. Review pending prompts and the installation journal before retrying a timeout.
- Trên laptop nghiệm thu Windows, lệnh Compose kiểm soát với năm tệp thử gắn chỉ đọc chạy hết 122,23 giây, vượt ngân sách cũ 120 giây dù không chạy schema guard. Trên `rc.7`, Docker có thể chỉ tạo container xác minh sau khoảng 493 giây. Bản sửa dành thêm tối đa 600 giây cho lệnh Compose có gắn tệp trên Windows: `VerifyingDatabaseRuntime` tối đa 720 giây và `StartingApplication` tối đa 990 giây; Linux vẫn 120/390 giây. Không đổi `--wait-timeout 360` hoặc bỏ kiểm tra schema; đây là giới hạn lệnh bên ngoài, không bảo đảm mọi host đạt. Trong thư mục instance, `runtime-verify.json` và `runtime-start.json` lưu thời điểm bắt đầu/kết thúc và kết quả từng bước, không lưu dữ liệu nhập. Nếu quá hạn, xem trạng thái Docker Desktop và quyền thư mục cài, đối chiếu journal và thao tác còn dang dở trước khi Retry; timeout không chứng minh migration hay schema hỏng.

## 4. Source và phát hành

- Dựng và kiểm gói trên đúng commit trước khi push. Đối chiếu CI và SHA của nhánh phát hành với ZIP. Nếu source thay đổi, dựng và kiểm lại. Quyết định merge thuộc chủ dự án.
- [GitHub Releases](https://github.com/dangtai111325/factoriX/releases) chứa hai tên ZIP, hai tệp SHA-256 và hướng dẫn. Kiểm tải ẩn danh từng tệp, xác nhận tag trỏ đúng commit và bảo toàn bản dự phòng.
- Kênh ứng dụng dùng GHCR theo digest và metadata ký trên Pages. Xem [thứ tự phát hành](ota-release.md#channels-and-publishing). Kiểm phiên bản và trạng thái của từng Agent sau phát hành.

### RabbitMQ acceptance

EDG-07 uses the management API on the isolated installation network from the app container. The packaged account must return HTTP 200 and the negative control must return HTTP 401. A timeout, a process failure or any other status fails the gate. Pass credentials only on standard input. Do not copy command diagnostics containing credentials into the report.
