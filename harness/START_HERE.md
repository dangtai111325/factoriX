# Start here — FactoriX Engineering Harness

**Bắt đầu:** `ssh vps`, xác minh checkout chuẩn và mở worktree của task và chạy agent từ thư mục đó. Bạn có thể yêu cầu tự nhiên; không cần thêm “hãy dùng harness” vào từng câu. Harness dẫn tới luồng nghiệp vụ, source thật, test, cập nhật tài liệu và bàn giao.

A request such as “thêm tính năng A”, “sửa lỗi B” or “xóa C” triggers the same workflow. The root [AGENTS.md](../AGENTS.md) is the automatic entrypoint for clients that discover project rules in their workspace. Start the client **inside the chosen VPS Git worktree**. An agent opened in an unrelated Windows workspace cannot discover a remote `AGENTS.md` solely because it can run SSH. Do not use a local mirror. Give an SSH-only agent the authoritative VPS worktree as its workspace context when starting the session; it must then load the root instructions, regardless of how subsequent requests are phrased. This applies to humans as the same runbook.

1. [Connect and verify](runbooks/access.md). Identify which branch is for work and which release actually runs; `sh harness/ops/preflight.sh` inspects the current worktree without changing it.
2. For new work, find the feature via `context`, agree the intended result, target and acceptance once, then create the separate task branch/worktree yourself (`sh harness/ops/open-feature.sh TASK_ID` from clean VPS main). Record scope. No second permission prompt for the worktree. For an interrupted task, run `python3 -B -m harness task resume TASK_ID` and reconcile if prompted.
3. Try `python3 -B -m harness context 'Widget cập nhật chậm sau khi đổi khoảng thời gian'`. It works from curated catalogs before building a graph. Open the cited source and tests directly. If a flow is not recognized, start with the [domain map](knowledge/index.md) and scoped `git grep`, then rerun `context --domain DOMAIN_ID`.
4. [Follow the workflow](rules/workflow.md): discover → impact → acceptance and baseline → implementation → verification → review documentation/graph → commit/CI/merge → sync VPS → deploy → smoke → scoped cleanup → handoff. Use [feature delivery](runbooks/feature-delivery.md) for product changes; for Harness/docs only, verify the merged checkout, do not restart Docker.
5. [Wiki](wiki/index.md) is the user-facing entrypoint; [technical reference](knowledge/technical-reference.md) points to the engineering contracts. Both describe the checked revision, not an assumed live environment.

Development verification stays isolated. After merge, perform the release and its post-deploy smoke through the authorized operating path in the approved plan, not from an isolated test runner. [Safety](rules/safety.md) and [verification](runbooks/verification.md) define when to mark a check blocked. [Recover or transfer a task](runbooks/recovery.md) without any previous chat.

For the initial decision card and optional **post-handoff** improvements to the Harness itself, use [plan and improve](runbooks/plan-and-improve.md).
