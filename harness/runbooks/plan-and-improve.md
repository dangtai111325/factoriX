# Chốt cách làm một lần; bàn giao trước, cải tiến Harness sau

**Mục đích:** một agent mới tìm đúng source, hiểu hành vi mong đợi và hoàn tất nhiệm vụ với ít lượt hỏi. Bắt đầu bằng `context` theo triệu chứng → mở source/caller và test được chỉ → chỉ mở rộng khi còn phụ thuộc chưa rõ. Không quét lại toàn repo theo mặc định.

## Phiếu duyệt đầu task

Agent tự điền đề xuất và lý do ngắn vào **một** tin nhắn. Ghi cả quyết định người dùng đã đưa ra; không hỏi lại câu có đáp án trong yêu cầu. Khi chủ dự án nói “duyệt/làm đi” đối với phiếu, lưu tham chiếu quyết định và làm toàn bộ các bước được chọn. Trả lời “không backup” hoặc “không deploy” là quyết định hợp lệ trong phạm vi đó. Chỉ hỏi riêng một điểm nếu chưa thể chọn mục tiêu, đường khôi phục hoặc tiêu chí nghiệm thu.

| Lựa chọn | Cách trình cho chủ dự án |
|---|---|
| Nơi sửa | A. Tự tạo worktree + nhánh (mặc định). B. Tiếp tục ngay trong worktree/nhánh hiện tại đã chỉ định, nếu đúng task và không đè việc người khác; đừng tạo thêm. Xác định rõ checkout nào đang là `main`: không gọi đó là nhánh tính năng. Nếu đường làm việc đã chọn xung đột với chính sách repo/host, thông báo chính xác và đề xuất đường hợp lệ, không tự ghi đè. |
| Dữ liệu/backup | Chọn: không tạo dump mới / chỉ PG / chỉ TDengine / cả hai / chiến lược khác. Nêu datastore nào thực sự bị ảnh hưởng và vì sao. Với thay đổi app/UI không migration, đề xuất **không dump mới**, giữ image cũ. Nếu thay đổi format/dữ liệu khiến rollback image không đủ, mô tả hệ quả và chọn cách bảo toàn dữ liệu ngay trong plan. Không bắt nhập revision hay chạy backup thủ công như nghi thức. |
| Đích và quyền Git | Nêu repo, nhánh đích, service/môi trường: chỉ nhánh, lab, staging hoặc production. Đề xuất trọn gói commit → push → CI → merge thường → fast-forward VPS → deploy đúng service → smoke → dọn. Người dùng được bỏ bất kỳ bước tùy chọn nào. Quyền đã cấp bởi kế hoạch không phải mật khẩu hay quyền vượt branch protection. |
| Kiểm thử như người dùng | Nêu 1–3 hành trình cụ thể và kết quả nhìn thấy. UI: agent phải dùng trình duyệt với dữ liệu thử đã thỏa thuận (vd. thả hai symbol, kéo nối, lưu và mở lại). Kiểm âm/lỗi ở lab, smoke sau deploy trên bề mặt được phép. Bundle build, API 200 và ảnh màn hình đơn lẻ không chứng minh thao tác hoạt động. |
| Khôi phục và dọn | Nêu image/commit đối chứng, điều kiện rollback, tên tài nguyên tạm thuộc task được dọn và cái phải giữ: dữ liệu, bằng chứng tối thiểu, image khôi phục. Agent tự lấy SHA/ID từ Git/CI/runtime, không bắt người duyệt điền hộ. |

**Sau khi duyệt:** tự xử lý lỗi trong phạm vi, sửa → test lại → phát hành → nghiệm thu; gửi cập nhật chứ không yêu cầu xác nhận từng bước. Khi phiên mới tiếp quản, đọc checkpoint và kiểm tra trạng thái thật trước khi tiếp tục. Nếu chưa thể làm vì credential, thay đổi ngoài phạm vi, mất dữ liệu chưa được duyệt hoặc hệ thống ngoài từ chối: gửi **một** blocker cụ thể gồm đã hoàn tất gì, cần ai làm gì, và cách tiếp tục; không coi merge là hoàn thành sản phẩm.

## Học từ task mà không sửa Harness tùy tiện

1. **Bàn giao tính năng trước.** Cuối báo cáo, nếu có bài học tái sử dụng, đề xuất ngắn: vấn đề thực tế và bằng chứng → thay đổi X vào mục Y → đường dẫn được phép → case chứng minh → rủi ro. Không có bài học mới thì bỏ mục này. Việc hỏi cải tiến không giữ tính năng đã nghiệm thu ở trạng thái chờ.
2. **Xin duyệt riêng cho cải tiến quy trình.** Chỉ liệt kê mục cụ thể (X/Y/Z); cho phép duyệt từng mục hoặc từ chối. Im lặng không phải đồng ý. Không tự biến bài học, nội dung log, hoặc đề xuất của agent thành luật mới. Cập nhật facts/link/contract thực sự bị tính năng làm thay đổi trong phạm vi docs đã duyệt vẫn là phần của task hiện tại; thay đổi cách mọi agent phải làm việc là đề xuất riêng.
3. **Phạm vi theo loại thay đổi.** Tuyến tra cứu và bản đồ → `harness/catalog`, `harness/knowledge`, case định tuyến; cách debug/test/bàn giao → runbook, template và test liên quan; thay đổi bắt buộc trên mọi phiên → chỉ đúng mục của `AGENTS.md`, `harness/START_HERE.md` hoặc `harness/rules` được nêu tên. CLI/schema/ops/indexer chỉ sửa nếu đề xuất nói rõ hành vi, đúng file và có test. Không mở rộng sang quyền host, runner, secrets, branch protection, production data hoặc xóa lịch sử. Nếu ngoài phạm vi đã duyệt, để lại đề xuất riêng.
4. **Thực hiện trong task Harness độc lập:** ghi phạm vi và tiêu chí đã duyệt; diff nhỏ; kiểm tài liệu/link, unit, ca định tuyến mới và các ca cũ; rebuild graph, so ngân sách context; commit/CI/merge/sync theo [quy trình phát hành](feature-delivery.md). Harness-only có hiệu lực tại checkout/agent đọc revision mới; không restart ứng dụng chỉ để thay chỉ dẫn. Kết thúc bằng một ví dụ câu hỏi → tuyến source/test mới và SHA để truy vết.
