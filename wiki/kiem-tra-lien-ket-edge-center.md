# Đọc trạng thái liên kết Edge–Center

Khi Center thiếu dữ liệu của một nhà máy, chọn đúng Edge trong **Fleet** và kiểm tra ba dấu hiệu riêng cho cùng một nguồn.

| Dấu hiệu | Cách đọc |
|---|---|
| Heartbeat | Xem lần cuối Center nhận heartbeat. Edge có thể gửi ra ngoài dù Center không thể mở kết nối ngược về Edge. |
| Live | Đối chiếu nguồn, thời điểm thu mẫu và giá trị mới nhất ở hai đầu. Trong lúc mất liên kết, Center có thể vẫn hiển thị mẫu cũ. Sau khi nối lại, kiểm tra thời điểm của mẫu phục hồi. |
| History | Theo dõi backlog và checkpoint theo từng origin. Center có thể đã ghi bền vững vào hộp nhận PostgreSQL trong khi dữ liệu còn chờ ghi vào Historian. Đối soát trên khoảng thời gian đã đóng. |

## Thử với từng nguồn được cấp quyền

1. Ghi lại giờ bắt đầu, danh tính, chu kỳ và chế độ lưu của từng nguồn. Tách thời gian trên thiết bị khỏi thời gian máy chủ nhận.
2. Khi một liên kết thử nghiệm bị gián đoạn, kiểm Edge tiếp tục thu tại chỗ và Center đánh dấu tuổi của giá trị trước đó. Kiểm các liên kết khác riêng biệt.
3. Khi nối lại, đối chiếu tiến độ áp dụng với biên nhận và lịch sử ở cùng khoảng giờ. Giá trị mới nhất có thể bỏ qua trạng thái trung gian. Xác nhận số mẫu trong kho theo chính sách lưu của từng nguồn.

Để đối soát tại nhà máy, lưu origin, thời điểm thu mẫu, chế độ lưu và checkpoint tương ứng. Khi báo cáo cần đủ lịch sử, kiểm tra các bản ghi trong Historian cho cùng khoảng thời gian. Đọc thêm [hướng dẫn vận hành Edge và Center](van-hanh-edge-center.md) hoặc [quy trình tái lập trong Harness](../harness/runbooks/replication-network.md).
