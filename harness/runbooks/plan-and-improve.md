# Nhận yêu cầu và làm đến khi bàn giao

Nếu yêu cầu thực thi chưa nói cách bàn giao, hỏi một lần theo [AGENTS.md](../../AGENTS.md) trước khi sửa: dùng mặc định hay có mục muốn đổi? Chỉ trao đổi mục muốn đổi; nếu anh đã chốt thì không hỏi lại. [Work Package](../templates/task.md) ghi phạm vi đã biết, không phải phiếu xin phép. Xem [governance](../rules/governance.md) về quyền và escalation.

- **Nơi sửa:** worktree `iiot-platform` đang có trên VPS. Giữ nguyên công việc không thuộc task. Chỉ dùng/tạo nhánh hay worktree khác nếu anh yêu cầu.
- **Code và test:** xác định source/contract/caller, sửa và commit local. Chạy unit/logic, contract, hồi quy và các kiểm tra khác thực sự liên quan bằng bộ hiện có. Với thay đổi ứng dụng, [nghiệm thu cùng bản vừa deploy trên từng đích đã chọn](feature-delivery.md#7-post-deploy-smoke-and-owner-selected-browser-acceptance). Chủ động tìm ca khó, không chỉ làm theo kịch bản đẹp. Fail thì sửa, commit và thử lại revision mới.
- **Không tự thêm:** backup, lab, IP/cổng khác, push Git, PR/merge, CI/CD. Các mục đó chỉ có nếu anh yêu cầu hoặc chọn trong plan. Nếu một lựa chọn thực sự cần cân nhắc (ví dụ test có thể làm mất dữ liệu), nêu ngắn lý do và hỏi trước khi chốt plan; không hỏi lặp lại từng mục khi anh đã chọn mặc định hoặc đã nêu rõ cách làm. Nếu anh nói không deploy, không thay container; nếu chỉ Harness/docs, không restart app. Lệnh mới nhất thay mặc định cũ.
- **Dọn và bàn giao:** mặc định dọn đúng đồ thử do task tạo; nếu anh dặn giữ, ghi tên/ID. Giao commit, build đã kiểm hoặc lý do không deploy, kết quả thật, phần chưa làm. Không nhận công khi chỉ chạy build hoặc smoke.

Chỉ cần hỏi khi một quyết định còn thiếu thực sự ảnh hưởng mục tiêu, quyền, dữ liệu không thể đảo ngược hoặc việc của người khác. Nếu tool/quyền thật đang chặn, nói rõ bước bị chặn và vẫn hoàn thành các kiểm tra còn làm được. Sau bàn giao, không tự đổi luật Harness từ bài học của task nếu chủ dự án chưa yêu cầu.
