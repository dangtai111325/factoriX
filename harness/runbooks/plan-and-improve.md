# Nhận yêu cầu và làm đến khi bàn giao

Yêu cầu thực thi rõ ràng của chủ dự án là điểm bắt đầu. Agent nắm mục tiêu, phạm vi và kết quả cần chứng minh; nếu được hỏi plan thì nêu ngắn cách sửa và bài kiểm. Không mặc định dựng một phiếu duyệt hay xin phép từng bước.

- **Nơi sửa:** worktree `main` đang có trên VPS. Giữ nguyên công việc không thuộc task. Chỉ dùng/tạo nhánh hay worktree khác nếu anh yêu cầu.
- **Code và test:** xác định source/contract/caller, sửa và commit local. Chạy unit/logic, contract, hồi quy và các kiểm tra khác thực sự liên quan bằng bộ hiện có. Với thay đổi ứng dụng, [nghiệm thu cùng bản vừa deploy ở `localhost:8080`](feature-delivery.md#7-post-deploy-smoke-and-owner-selected-browser-acceptance). Chủ động tìm ca khó, không chỉ làm theo kịch bản đẹp. Fail thì sửa, commit và thử lại revision mới.
- **Không tự thêm:** backup, lab, IP/cổng khác, push Git, PR/merge, CI/CD. Các mục đó chỉ có nếu anh yêu cầu hoặc chọn trong plan. Nếu một lựa chọn thực sự cần cân nhắc (ví dụ test có thể làm mất dữ liệu), nêu ngắn lý do và hỏi trước khi chốt plan; không biến danh sách này thành câu hỏi bắt buộc cho mọi task. Nếu anh nói không deploy, không thay container; nếu chỉ Harness/docs, không restart app. Lệnh mới nhất thay mặc định cũ.
- **Dọn và bàn giao:** mặc định dọn đúng đồ thử do task tạo; nếu anh dặn giữ, ghi tên/ID. Giao commit, build đã kiểm hoặc lý do không deploy, kết quả thật, phần chưa làm. Không nhận công khi chỉ chạy build hoặc smoke.

Chỉ cần hỏi khi một quyết định còn thiếu thực sự ảnh hưởng mục tiêu, quyền, dữ liệu không thể đảo ngược hoặc việc của người khác. Nếu tool/quyền thật đang chặn, nói rõ bước bị chặn và vẫn hoàn thành các kiểm tra còn làm được. Sau bàn giao, không tự đổi luật Harness từ bài học của task nếu chủ dự án chưa yêu cầu.
