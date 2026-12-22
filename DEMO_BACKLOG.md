# Demo V1 — lịch sử thu hẹp phạm vi

**Phạm vi lịch sử trước bản OTA** (xem [quy trình hiện hành](harness/runbooks/ota-release.md)). Demo V1.0.0 là installer-only, OTA tạm dừng; Linux nghiệm thu tối thiểu, Windows chỉ đóng gói, không ghi Windows PASS. Xem [runbook bộ cài](harness/runbooks/installer-release.md) và [COMMERCIALIZATION_BACKLOG.md](COMMERCIALIZATION_BACKLOG.md) để tra hạng mục, SHA/module, phụ thuộc, kiểm thử và tiêu chí. Các hàng dưới giữ bối cảnh lịch sử, không phải gate demo.

[Demo v1.0.0 ban đầu do chủ dự án công bố](https://github.com/dangtai111325/factoriX/releases/tag/v1.0.0) từ commit `ce92486365879461c95e00911d1bb250bd4f461a`. Công bố không xác nhận quyền phân phối thương mại hay hoàn thành việc đối chiếu giấy phép và mã nguồn tương ứng. Bản rebuild ngày 17/12/2026 từ `ef5e46b866c7a75835b8a693b8b5e5ffe63b0912` đã đạt 46/46 cổng Linux trên ZIP SHA-256 `882a020ea551d781ac83590ff40c0482cf0622cfd35bcabb515078d6942f0020` (243.038.406 byte). Windows runtime chưa chạy, OTA vẫn tắt. Xác minh commit và checksum trên trang release trước khi dùng; bộ cài đã đạt cục bộ không tự động thay bộ tải công khai.

| Hoãn theo kế hoạch cũ | Rủi ro còn lại | Khi nào mở lại |
|---|---|---|
| G0/G6: 530 ca, 12 giao thức, soak, 10 bản liên tiếp, cold-cache toàn ma trận | Chưa biết độ ổn định dài hạn hoặc cấu hình hiếm | Trước pilot nhiều khách hàng hoặc thay connector, engine, kiến trúc |
| G1/G2: RBAC đa tenant đầy đủ, audit và đánh giá bảo mật nâng cao | Chưa đủ bằng chứng phân tách tổ chức | Trước triển khai dữ liệu nhạy cảm hoặc nhiều khách hàng |
| G3: backup mã hóa và phục hồi đồng bộ PG/TD/RMQ/outbox/spool, checkpoint, nâng major DB, rollback sau ghi không tương thích | Không được tự khôi phục dữ liệu cũ hay nâng schema qua OTA V1 | Trước thay đổi schema, lưu trữ, credential hoặc dependency qua OTA |
| G4/G5: fleet, Agent tự cập nhật, OTA offline, HA, không gián đoạn | Gián đoạn lấy mẫu khi thay app, Agent cố định | Khi cần cập nhật hạ tầng hoặc yêu cầu SLA |
| G4/G8: threshold/rotation/refresh tự động, HSM, Authenticode, ACL enterprise, BitLocker/TPM/KMS, xóa an toàn | Cần tự giữ khóa, làm mới đúng hạn; không có bảo đảm chống mất máy | Trước phân phối thương mại hoặc yêu cầu kiểm toán |
| G8: SBOM nâng cao, entitlement, kiểm định licensing thương mại, retention/benchmark | Không tuyên bố chứng nhận hoặc quyền thương mại | Trước khi bán, mở rộng khách hàng hoặc thay chính sách lưu trữ |

Bảo toàn dữ liệu, quyền, kiểm SHA, notices và CI vẫn bắt buộc. Các điều kiện chữ ký, apply và rollback OTA chỉ có hiệu lực khi chủ dự án mở lại OTA.
