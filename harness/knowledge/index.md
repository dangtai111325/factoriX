# Engineering knowledge

- [System map](architecture.md), [glossary](glossary.md), [technical reference](technical-reference.md), [known discrepancies](discrepancies.md).
- Use `python3 -B -m harness map` for domain IDs, exact entrypoints, tests and curated flows. The [domain catalog](../catalog/domains.json) owns machine-readable routing. The [flow catalog](../catalog/flows.json) connects cross-process entrypoints without pretending every edge is a function call.
- [Contract catalog](../catalog/contracts.json), [invariants](../catalog/invariants.json) and [feature status](../catalog/features.json) must be checked against the current source. Observation of a production action requires separate evidence; this harness does not collect production data.
- [Installer release workflow](../runbooks/installer-release.md), [commercialization backlog](../../COMMERCIALIZATION_BACKLOG.md), and the [signed application update workflow](../runbooks/ota-release.md), including recovery and qualification limits.

## Từ yêu cầu người dùng đến source và bài kiểm tra

Bắt đầu với [START_HERE](../START_HERE.md) trên checkout chuẩn. Tách triệu chứng, quyền, vai Edge/Center, nguồn dữ liệu và thao tác mong muốn. Xem [Wiki theo quy trình](../../wiki/README.md) để hiểu mục đích của màn hình; [sổ tay Console](../../wiki/thao-tac-web-console.md) ghi tên các điều khiển, không xác định contract nội bộ. Tra domain dưới đây, đọc hai đầu của luồng và test trước khi sửa. Một thay đổi có thể đi qua nhiều hàng.

| Yêu cầu hoặc triệu chứng | Đọc trước | Sau đó kiểm |
|---|---|---|
| Cài trên máy mới, first-run, đăng nhập, quyền | [Installation](domains/installation-fleet.md), [session](domains/auth-session.md) | Setup/Manager, role của instance vs quyền session, [schema](domains/schema-migrations.md); không suy rằng port khỏe là đăng nhập được |
| Tìm/menu, Overview, cây nhà máy hoặc graph | [Console](domains/web-console.md), [search](domains/explorer-search.md), [Overview](domains/health-overview.md), [factory](domains/factory-model.md) | Component/route → router → query/dữ liệu; kiểm scope Site, node mirror, trạng thái rỗng và quyền |
| Connection, preview, địa chỉ OT, mapping và Signals | [Commissioning](domains/connections-commissioning.md), [signals](domains/signals-collector.md), [transport](domains/ot-transports.md), [policy mạng](domains/ot-network-policy.md) | Connector và trường cấu hình theo protocol, boundary Collector; không thử endpoint thật chỉ để debug |
| Mất dữ liệu, chậm hoặc chất lượng kém | [Worker](domains/acquisition-runtime.md), [delivery](domains/acquisition-delivery.md), [ingestion](domains/center-ingestion.md), [freshness](domains/live-freshness.md), [live store](domains/live-state-store.md) | Trace config → đọc thiết bị → batch → ghi → cache/stream. Tách thời gian nguồn, nhận và ghi; không xóa queue hoặc DB để chẩn đoán |
| Rule, Data Models, ghi theo điều kiện, lịch sử/export | [Models](domains/data-models.md), [storage](domains/storage-management.md), [recording](domains/recording-outbox.md), [historian](domains/historian-read.md) | Phân biệt giá trị live, snapshot, raw/stored/reconstructed, định nghĩa binding và dữ liệu lịch sử |
| Widget, template, canvas, save/publish | [Dashboards](domains/dashboards.md) | Phân biệt draft, revision publish, trình xem, nguồn dữ liệu và scope; không publish lên live để thử |
| Edge/Center, ghép cặp, sync, backfill | [Fleet](domains/installation-fleet.md), [replication](domains/replication-edge.md) | Danh tính, TLS, peer/scope → queue → cursor/checkpoint; phân biệt sync với OT local |
| Dữ liệu bị xóa/đề xuất reset, migration hoặc release | [Reset](domains/telemetry-reset.md), [schema](domains/schema-migrations.md), [runtime](domains/platform-runtime.md), [release](../runbooks/installer-release.md) | Không chạy reset/purge/restore, thay cấu hình hoặc publish chỉ vì yêu cầu chưa rõ; theo đúng phạm vi, permission và [safety](../rules/safety.md) |
| Ứng dụng, key và quyền xuất từ Edge | [Application credentials, exact grants and Edge onward consent](domains/integration-access.md) | Kiểm grant, origin/epoch, revision và xác nhận của Center |
| Data API, Explorer, lịch sử và stream | [Public v1 Data API, Explorer, history and stream](domains/integration-data-api.md) | Kiểm point ID, quyền ứng dụng, quality và history mode |
| MQTT, webhook và retry | [MQTT and webhook output delivery and integration metrics](domains/integration-outputs.md) | Theo destination, quyền khi gửi lại và kết quả từng lần gửi |
| Quy tắc cảnh báo, incident và ACK | [Owner alarm rules, incidents, acknowledgements and replicated events](domains/alarm-management.md) | Theo owner, revision, chuyển trạng thái và đích sự kiện |
| Mẫu báo cáo, ca, lịch, tải file | [Report definitions, historical computation, schedules and private artifacts](domains/report-jobs.md) | Đối chiếu kỳ, độ phủ từng nguồn, revision và quyền tải hiện tại |
| Nguồn trùng tên, công thức, graph và dependency | [Shared operator source lookup, Data Inspector and dependency graph](domains/operator-sources.md) | Đối chiếu serving UUID, dữ liệu lần đánh giá và quyền xem nguồn |
| Người dùng, phân quyền, audit và sức khỏe | [Role-based console, account management, audit and system health](domains/operator-administration.md) | Đối chiếu quyền route, trạng thái user và phạm vi phép đo |

Ví dụ với thay đổi ở màn hình Historian:

```sh
python3 -B -m harness context --domain historian-read --budget 12000 'thêm một chế độ lọc theo phạm vi nguồn'
python3 -B -m harness test-plan --domain historian-read --budget 12000 'thêm một chế độ lọc theo phạm vi nguồn'
```

Đọc entrypoint UI và request thật, đối chiếu nguồn/quyền và contract backend; chọn test có thể phát hiện sai phạm vi, thiếu dữ liệu hoặc màn hình rỗng. Sau sửa, theo [workflow](../rules/workflow.md), kiểm wiki/knowledge/graph và ghi test đã chạy, SHA, môi trường, phạm vi chưa chạy. `budget_insufficient` nghĩa là tăng `--budget` hoặc chọn `--domain` chính xác, không bỏ phần safety để lấy output ngắn.
