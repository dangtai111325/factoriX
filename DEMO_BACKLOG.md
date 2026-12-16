# Demo V1 — phạm vi hoãn, 16/12/2026

`DEFERRED_DEMO_SCOPE` không phải PASS, cũng không xóa kết quả cũ. Quy trình hiện tại: [runbook](harness/runbooks/ota-release.md). Giữ bằng chứng và giới hạn phục hồi ở [recovery](tools/recovery/README.md). Các gate thương mại G0–G8 trong kế hoạch trước giữ giá trị lịch sử, không thay chính sách CI hay quyền truy cập.

| Hoãn theo kế hoạch cũ | Rủi ro còn lại | Khi nào mở lại |
|---|---|---|
| G0/G6: 530 ca, 12 giao thức, soak, 10 bản liên tiếp, cold-cache toàn ma trận | Chưa biết độ ổn định dài hạn hoặc cấu hình hiếm | Trước pilot nhiều khách hàng hoặc thay connector, engine, kiến trúc |
| G1/G2: RBAC đa tenant đầy đủ, audit và đánh giá bảo mật nâng cao | Chưa đủ bằng chứng phân tách tổ chức | Trước triển khai dữ liệu nhạy cảm hoặc nhiều khách hàng |
| G3: backup mã hóa và phục hồi đồng bộ PG/TD/RMQ/outbox/spool, checkpoint, nâng major DB, rollback sau ghi không tương thích | Không được tự khôi phục dữ liệu cũ hay nâng schema qua OTA V1 | Trước thay đổi schema, lưu trữ, credential hoặc dependency qua OTA |
| G4/G5: fleet, Agent tự cập nhật, OTA offline, HA, không gián đoạn | Gián đoạn lấy mẫu khi thay app, Agent cố định | Khi cần cập nhật hạ tầng hoặc yêu cầu SLA |
| G4/G8: threshold/rotation/refresh tự động, HSM, Authenticode, ACL enterprise, BitLocker/TPM/KMS, xóa an toàn | Cần tự giữ khóa, làm mới đúng hạn; không có bảo đảm chống mất máy | Trước phân phối thương mại hoặc yêu cầu kiểm toán |
| G8: SBOM nâng cao, entitlement, kiểm định licensing thương mại, retention/benchmark | Không tuyên bố chứng nhận hoặc quyền thương mại | Trước khi bán, mở rộng khách hàng hoặc thay chính sách lưu trữ |

Không hoãn xác minh chữ ký, quyền admin, bảo vệ khóa cục bộ, không lộ bí mật, notices và quyền sử dụng thực tế, bảo toàn dữ liệu đã lưu, rollback app tương thích, hai hệ điều hành và CI bắt buộc.
