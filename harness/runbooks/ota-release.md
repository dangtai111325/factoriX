# Runbook OTA, bộ cài online và khóa ký FactoriX

Tài liệu vận hành/engineering chuẩn cho nhánh beta `v1.0.0-beta.1` trên checkout VPS `/srv/dangtai/iiot-platform/repo`. Quyết định đã duyệt gần nhất thay thế bộ cài offline cũ bằng gói online app-only và OTA image app qua GHCR; các gate G0–G8, bảo mật, phục hồi và 530 ca vẫn giữ nguyên. Tài liệu này không cấp quyền phát hành, không thay thế git/CI hay chấp thuận điều khoản nhà cung cấp.

## 1. Hiện trạng đã kiểm chứng

- Checkout thật: `/srv/dangtai/iiot-platform/repo`, nhánh `release/1.0.0-ota-security`; không dùng mirror Windows. `main`/live `8080` không được đổi trong các tranche này.
- **Installer:** gói online chỉ chứa image ứng dụng FactoriX; sau khi người dùng xác nhận kế hoạch mới tải ba image chính thức PostgreSQL 17.11 Alpine, RabbitMQ 4.4.0 management Alpine, TDengine 3.4.3.9 Linux/amd64 bằng digest ghim. Không đóng gói lại image phụ thuộc. `.demo.11` (ZIP private 242226742 bytes, SHA-256 `397cc2d317754c2093eee75d3e267cbf8f6dd9a7d5547c02bad15e74e8af0be7`) đạt **46/46 kiểm tra bắt buộc Linux trên cache ấm, 3 SKIP** (`WIN-01`, `WIN-02`, `SEN-02`). Chưa đạt cache lạnh, Windows hay mở `8080`/browser; chưa phải bản phát hành.
- **OTA hiện có:** kiểm TUF ký cục bộ, schema 2 `remote_oci`, provenance gói, export metadata-only local, và `--stage-image` chỉ điền Docker cache. Bằng chứng kỹ thuật: commit `890a39436e7914f95728ca9880b6496402c40190` với 115 test bin Rust + 5 CLI trên fixture ký schema 2 và Docker giả lập; bản trước `7d825fa` Python 181 passed/8 skipped/19 subtests. Chưa gọi `regctl`/GHCR/Pages thật, chưa ký thật, chưa thay container hay rollback.
- **Cấu trúc đích:** 4 container riêng (`postgres`, `rabbitmq`, `tdengine`, `app`) trong một Compose project UUID; ba service dữ liệu không mở cổng host; Compose giữ `pull_policy: never`.
- **Chưa có:** trusted installed baseline, Agent nền/duyệt/reauth, apply/rollback/chuỗi ≥10, phục hồi tích hợp TDengine+RabbitMQ/outbox, expiry/retention/deploy workflow, client thật kéo GHCR, key generator/ACL local, artifact public.

## 2. Nơi lưu và kênh phát hành

- GitHub repo hiện tại `dangtai111325/factoriX`: Releases chỉ cho ZIP app-only + `.sha256` + notices, không phải nguồn OTA online. Không ghi đè tag/asset đã ký, không phát sinh phí ngoài phạm vi được duyệt.
- GitHub Pages: metadata/chứng thực nhỏ theo snapshot bất biến; chỉ nhận export đã xác minh, không chứa ZIP/khóa/file cũ. Publish phải là bước nguyên tử và giữ metadata cũ cho client đang nâng cấp.
- GHCR chỉ image FactoriX app: `ghcr.io/dangtai111325/factorix-appliance-staging` cho `staging` và `ghcr.io/dangtai111325/factorix-appliance` cho `internal`. `stable` bị từ chối. Không đưa image PostgreSQL/RabbitMQ/TDengine lên GHCR.
- Quyền ghi GitHub/GHCR là kênh riêng, không được đồng nhất với khóa ký TUF. Không đưa PAT/token vào ZIP, Agent hay log.

## 3. Khóa ký: mô hình, giữ và bàn giao

- Hiện **chưa có khóa production thật** và chưa có công cụ sinh khóa/ACL owner hoàn chỉnh. Không sinh khóa production trên VPS; chỉ dùng khóa synthetic ephemeral trong fixture test, không dùng cho phát hành.
- Chủ dự án tạo/giữ **bốn cặp TUF** ngoài repo: `root` offline; `targets`, `snapshot`, `timestamp` cho ký phát hành/làm mới. Khóa riêng và backup mã hóa nằm ngoài Git, không nằm trong Downloads/OneDrive đồng bộ ngầm, ZIP, CI hoặc VPS. Chỉ công khai root pin/tệp đã ký mới được đưa lại; không gửi private key qua chat.
- POSIX hiện kiểm file thường không symlink, PEM không mật khẩu, quyền `0600`. Trên Windows native, `load_signer` dùng bộ kiểm ACL chỉ đọc: ổ cố định NTFS, file và thư mục cha trực tiếp phải có protected DACL chỉ cho đúng SID tài khoản hiện tại (không chấp nhận ACE cho Everyone/SYSTEM/Administrators), owner khớp SID, không ACE kế thừa/callback/deny, không reparse/symlink/hardlink thừa; đã thử thật bằng file giả trên máy Windows. Bộ này chỉ đọc khóa đã được cấp quyền sẵn: chưa có keygen/TUF store/publish native Windows, và vẫn cần tự bảo vệ ổ đĩa/BitLocker và quy trình mất máy/backup; không giả định POSIX mode bảo vệ Windows.
- **Sinh khóa POSIX (slice đã có, chưa phải trình ký Windows):** trên máy local dùng filesystem POSIX được bảo vệ, tạo các thư mục riêng owner-only `0700` ngoài Git/cloud sync, ví dụ `root` trên ổ/khóa offline riêng và `targets`, `snapshot`, `timestamp` trên vùng signing. Mỗi lệnh chỉ tạo đúng một khóa mới, không ghi đè file cũ/symlink, không tự sửa quyền thư mục, trả về `role`, `filename`, public `key_id` và `disk_encryption_verified:false` (không khẳng định đã mã hóa ổ đĩa):
  `python3 -B -m tools.release channel keygen --role root --key-dir <thư-mục-0700> --apply` (tương tự cho `targets`, `snapshot`, `timestamp`). Thiếu `--apply` thì không ghi gì. Key generator từ chối Windows native và chưa tự động hóa backup/mất khóa; giữ ngoài repo và sao lưu mã hóa theo quy trình của bạn. Lệnh `channel init` hiện dùng đường dẫn file khóa từng role để tạo metadata công khai; chỉ root công khai và metadata đã ký được đưa vào bản cài/phát hành.
- Root public phải được chốt và ghim vào bản cài/binary tin cậy **trước khi build bản cuối**; việc nhúng root sau build sẽ buộc build/requalify lại. Trình tự: ghim root công khai → build đúng commit sạch sau merge → nghiệm thu ZIP Linux+Windows đúng SHA → xác minh image app trên namespace đã chặn → chủ dự án ký metadata bên ngoài trỏ đúng ZIP/image/provenance → verify độc lập → xuất Pages/deploy theo quyền đã duyệt.
- Khóa `root` không dùng mỗi lần phát hành. Gia hạn/phát hành chỉ dùng khóa tối thiểu cần thiết; `root` chỉ xoay bởi chủ dự án offline với chữ ký nối tiếp và kiểm lại root công khai.
- Các thời hạn mặc định trong `tools/release/channel.py`: root 365 ngày, targets 30 ngày, snapshot 14 ngày, timestamp 24 giờ. Không kéo dài TTL để né sự cố.
- Ký TUF không thay chữ ký Authenticode/SmartScreen của EXE; không làm mất cảnh báo hệ điều hành.

## 4. Trình tự phát hành beta/G8

1. Xác nhận chính sách `internal`/`staging`; `stable` giữ nguyên. Chuẩn bị thẩm định quyền/pháp lý TDengine và ba phụ thuộc, đặc biệt thông báo `LicenseRef-TAOSData-Commercial` trong start-up script.
2. Chuẩn bị root public + nguồn ghim, sau đó build đúng commit sạch sau merge bằng builder chuyên dụng; không sửa ZIP sau ký.
3. Nghiệm thu đúng ZIP trên Linux và Windows sạch cache, cổng `8080` trống, đủ RAM/disk; lưu kết quả/cleanup. Chỉ sau đó mới cho phép proof registry.
4. Đẩy đúng image app đã dựng vào `staging`, kiểm `regctl` manifest/config exact, ký schema 2 kèm provenance. Quét toàn bộ layer/config/SBOM/notices trước khi chuyển công khai.
5. Chủ dự án chạy ký local; verify độc lập bằng `tools.release channel verify`/`factorixctl update check`. Xuất Pages local và kiểm intake/deploy snapshot + timestamp cuối; giữ lịch sử cần cho client nâng cấp.
6. Phát hành Releases công khai đúng ZIP/SHA/notices sau khi đủ gates; kiểm tải ẩn danh. `internal` chỉ bật cuối cùng cho bản beta đã nghiệm thu; `stable` không bật.
7. Bàn giao commit/SHA/ZIP/image digest, kết quả thật từng gate/ca, việc chưa kiểm và người duyệt.

## 5. Kiểm tra, staging và giới hạn hiện tại

- `factorixctl update check` kiểm metadata TUF, chống rollback/hết hạn, ghi state riêng tư dưới `--state-dir`, không thay đổi installation. `--artifact-out` là đường chẩn đoán ZIP, không phải luồng OTA online chính.
- `factorixctl update check --stage-image --installed-version <version>` chỉ kiểm/kéo đúng `repository@manifest_digest` đã ký vào Docker cache; không đọc ZIP, không chạy container. Cờ `apply_authorized` luôn `false`; `staged_image.engine_id` chỉ là thông tin. Pull lỗi có thể để lại cache dở; retry sẽ inspect trước.
- `factorixctl update verify-installed-source --instance <UUID> --channel staging|internal --repository <thư-mục-metadata-local> --root <root-công-khai>`
  (chẩn đoán chỉ đọc) xác minh TUF với root do người gọi cung cấp trước khi mở registry/Docker, rồi so metadata bản cài và bốn container quan sát được với schema 2/provenance ký: version, commit, hash manifest/Compose, package fingerprint và app alias/config/local manifest digest. Thành công có `signed_source_match.status="match"` nhưng `original_zip_reverified:false`, `installed_state_freshness_verified:false`, `publisher_authenticity_verified:false`, `apply_authorized:false`; đây không phải local enrollment, không chứng minh kênh hiện hành sau các lần cập nhật trước, không kiểm DB/health runtime và không cấp quyền apply. Không nhận URL từ xa; mỗi lần kiểm dùng cache TUF tạm, không lưu rollback lâu dài.
- `tools.release channel export-pages --repository ... --root ... --channel {staging,internal} --output ...` chỉ xác minh và xuất metadata local, không upload Pages. Chạy `python3 -B -m harness docs-check` và test liên quan trước khi commit.
- Chưa có lệnh apply/rollback phía người dùng, chưa có Agent nền/duyệt/reauth, chưa có Pages deploy workflow hay đồng bộ `internal`; mọi tuyên bố OTA end-to-end cho đến khi các gate này có bằng chứng thực là chưa đạt.

## 6. Gia hạn, thu hồi, phục hồi và dọn dẹp

- **Gia hạn metadata:** khi gần hạn timestamp/snapshot/targets, chủ dự án ký lại trên máy local bằng đúng khóa role, xuất lại Pages theo snapshot cũ/mới; app đang cài vẫn chạy nếu metadata hết hạn nhưng OTA phải từ chối rõ. Không hẹn giờ ký tự động khi máy chủ khóa tắt.
- **Thu hồi kênh:** phát hành pointer `withdraw` có chữ ký, xuất và triển khai timestamp cuối; client phải báo withdrawn và không tải tiếp. Thu hồi không xóa dữ liệu/container đã cài.
- **Phục hồi:** chưa có apply giao dịch; thiết kế bắt buộc journal bền, khóa daemon/instance, barrier maintenance, recovery point phù hợp, verify trước commit và `MANUAL_RECOVERY_REQUIRED` khi trạng thái không xác định. Không tự khôi phục snapshot cũ sau khi bản mới đã nhận dữ liệu mới. Chỉ rollback khi chứng minh không mất dữ liệu. Giữ tối đa active + N/N−1 đủ điều kiện phục hồi cùng candidate, không prune toàn bộ Docker.
- **Hợp đồng chuyển trạng thái (test-only, chưa phải Agent hay journal sản phẩm):** `Staged → ReplacementIntent → CandidateVerified → CommitIntent → Committed`; nhánh trước điểm không thể quay lại `ReplacementIntent/CandidateVerified → RollbackIntent → RolledBack`. Mọi lần chuyển phase phải ghi bền trước rồi mới thực hiện hiệu ứng (`RecordOnly` không có tác động host); `CommitIntent` là điểm không quay lại, sau đó kể cả candidate lỗi/mất/không rõ trạng thái cũng không tự rollback mà chỉ hoàn tất forward hoặc `ManualRecoveryRequired`. Chỉ thay app, chỉ khi identity instance/daemon/dữ liệu khớp, hiện đang fence writer và prior image bất biến còn xác minh được; không có database restore tự động. Điều kiện mất fence/prior/thừa nhận placement lạ đều dừng thủ công. Trong test Linux hiện có thêm một journal một slot tách riêng (`ota-journal.json`) kiểm tra ghi bền phase trước khi trả action, khóa loại trừ lẫn nhau, từ chối file symlink/khác binding/hỏng/quá kích thước, và chỉ ghi `Committed` khi executor tương lai xác nhận commit bền; journal này chưa được biên dịch vào binary sản phẩm, chưa có actuator/barrier/khóa Agent, và chưa kiểm durability khi mất điện hay trên Windows. Phần test-only này không thay thế barrier, khóa, enrollment, auth/reauth hay actuator thật.
- **Dọn dẹp:** chỉ xóa tài nguyên đúng ownership/label/ID; không dùng `docker system prune`, `docker volume prune`, xóa volume/broker/Historian hay đụng dữ liệu thật để chạy test. Dọn scratch/candidate lỗi theo phạm vi retention sau khi giữ bằng chứng cần thiết.

## 7. Quan hệ với các kế hoạch trước

- Kế hoạch một-lần-bấm/TUF/GHCR/Pages đã duyệt thay thế lựa chọn repo phân phối riêng, package private và kế hoạch ZIP offline cũ. Quyết định owner gần nhất cho phép công khai nguồn sau giai đoạn beta/gates, nhưng không tự động cấp quyền phát hành bây giờ.
- Kế hoạch G0–G8 vẫn quản trị security/recovery, migration có kiểm soát, QA 530 ca, J1–J5/soak và bằng chứng trước merge/deploy. Xem [quy trình kiểm thử](verification.md), [quy trình bàn giao](feature-delivery.md), [wiki người dùng](../../wiki/README.md).
