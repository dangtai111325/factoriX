# Start here — FactoriX Engineering Harness

**Mặc định:** sửa và commit local ngay trong worktree `iiot-platform` tại `/srv/dangtai/iiot-platform/repo` trên VPS. Không dùng mirror Windows, không tự tạo nhánh/worktree, lab hay backup; không push, mở PR, chạy CI/CD hoặc đồng bộ GitHub nếu anh không yêu cầu.

1. [Xác minh checkout](runbooks/access.md), kiểm HEAD/status và đọc scope mới nhất. Nếu yêu cầu triển khai chưa nêu cách bàn giao, hỏi một lần theo [AGENTS.md](../AGENTS.md) trước khi sửa; đã chốt thì làm tự chủ. Câu hỏi chỉ đọc hoặc yêu cầu xem plan không cho phép sửa.
2. Dùng `python3 -B -m harness context 'mô tả triệu chứng'` để tìm source, contract và test. Đọc code thật và các nơi gọi; nếu chưa khớp, dùng [bản đồ từ yêu cầu đến source](knowledge/index.md#từ-yêu-cầu-người-dùng-đến-source-và-bài-kiểm-tra) để chọn domain rồi tìm source, contract, luồng và test theo phạm vi. Nếu lệnh báo `budget_insufficient`, dùng `--domain` và `--budget 12000`.
3. Theo [workflow](rules/workflow.md): sửa → commit local → chạy test liên quan. Với thay đổi ứng dụng, [build/deploy đúng commit local lên từng bản thử đã chọn và nghiệm thu qua UI](runbooks/feature-delivery.md#7-post-deploy-smoke-and-owner-selected-browser-acceptance). Nếu lỗi, sửa → commit → kiểm lại đúng bản mới. Chỉ sửa Harness/docs thì không build, không restart app.
4. Dọn tài nguyên thử do task tạo, trừ phần chủ dự án bảo giữ. Bàn giao SHA, kết quả thật và phần chưa kiểm. Xem [safety](rules/safety.md), [verification](runbooks/verification.md) và [recovery](runbooks/recovery.md) khi cần.

[Wiki](wiki/index.md) và [knowledge](knowledge/technical-reference.md) trỏ về tài liệu chuẩn. [Phạm vi và lựa chọn ngoài mặc định](runbooks/plan-and-improve.md) không phải phiếu hỏi bắt buộc. Nếu dùng agent qua SSH, đặt chỗ làm việc của agent vào checkout VPS hoặc bảo agent đọc rõ `AGENTS.md` ở đó; một cửa sổ mở ở Windows không tự nạp luật từ máy khác.

Khi liên quan, đọc [governance](rules/governance.md) về vai trò, quyền, quyết định và nghiệm thu. Đây không phải cổng xin duyệt bổ sung.

Áp dụng [tiêu chí bàn giao 100% và tính dùng chung](rules/industrial-delivery.md) từ lúc lập phạm vi. Dùng `handoff-check` để đối chiếu Git với từng hạng mục và cài đặt. Không ghi thông tin riêng của môi trường thử vào sản phẩm, tài liệu dùng chung hay fixture.
