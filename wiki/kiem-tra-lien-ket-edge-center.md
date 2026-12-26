# Đọc trạng thái liên kết Edge–Center

Khi Center thiếu dữ liệu của một nhà máy, chọn đúng Edge trong **Fleet** và kiểm tra ba dấu hiệu riêng cho cùng một nguồn.

| Dấu hiệu | Cách đọc |
|---|---|
| Heartbeat | Xem lần cuối Center nhận heartbeat. Edge có thể gửi ra ngoài dù Center không thể mở kết nối ngược về Edge. |
| Live | Đối chiếu nguồn, thời điểm thu mẫu và giá trị mới nhất ở hai đầu. Trong lúc mất liên kết, Center có thể vẫn hiển thị mẫu cũ. Sau khi nối lại, kiểm tra thời điểm của mẫu phục hồi. |
| History | Theo dõi backlog và checkpoint theo từng origin. Center có thể đã ghi bền vững vào hộp nhận PostgreSQL trong khi dữ liệu còn chờ ghi vào Historian. Đối soát trên khoảng thời gian đã đóng. |

## Ví dụ từ phép thử hai Edge

Trong fixture tổng hợp, khi phép thăm dò ngược báo không tới được Edge, cả hai heartbeat vẫn cập nhật **ONLINE**, cả hai nguồn Live tiếp tục tăng sequence và hai checkpoint nhận History đều tiến. Vì vậy, trước khi ghép cặp lại, hãy đối chiếu ba dấu hiệu trong bảng và xác nhận installation ID của Edge.

Trong một lần đứt đường truyền 1 giờ, mỗi Edge vẫn ghi 60 lần tại chỗ. Center giữ mẫu cuối trong suốt thời gian mất liên kết. Khi mở lại đường truyền, Center nhận đúng sequence mới nhất của cả hai nguồn sau khoảng 22 giây. Thời gian này là một kết quả quan sát trong fixture, phụ thuộc lịch thử lại và tải của hệ thống.

Để đối soát tại nhà máy, lưu origin, thời điểm thu mẫu, chế độ lưu và checkpoint tương ứng. Khi báo cáo cần đủ lịch sử, kiểm tra các bản ghi trong Historian cho cùng khoảng thời gian. Đọc thêm [hướng dẫn vận hành Edge và Center](van-hanh-edge-center.md) hoặc [quy trình tái lập trong Harness](../harness/runbooks/replication-network.md).
