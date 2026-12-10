# Start here — FactoriX Engineering Harness

**Bắt đầu:** `ssh vps`, chọn worktree FactoriX đã duyệt và chạy agent từ thư mục đó. Bạn có thể yêu cầu tự nhiên; không cần thêm “hãy dùng harness” vào từng câu. Harness dẫn tới luồng nghiệp vụ, source thật, test, cập nhật tài liệu và bàn giao.

A request such as “thêm tính năng A”, “sửa lỗi B” or “xóa C” triggers the same workflow. The root [AGENTS.md](../AGENTS.md) is the automatic entrypoint for clients that discover project rules in their workspace. Start the client **inside the chosen VPS Git worktree**. An agent opened in an unrelated Windows workspace cannot discover a remote `AGENTS.md` solely because it can run SSH. Do not use a local mirror. Give an SSH-only agent the authoritative VPS worktree as its workspace context when starting the session; it must then load the root instructions, regardless of how subsequent requests are phrased. This applies to humans as the same runbook.

1. [Connect and verify](runbooks/access.md). Identify which branch is for work and which release actually runs; `sh harness/ops/preflight.sh` inspects the current worktree without changing it.
2. For new work, use a separate branch/worktree and record scope. For an interrupted task, run `python3 -B -m harness task resume TASK_ID` and reconcile if prompted.
3. Try `python3 -B -m harness context 'Widget cập nhật chậm sau khi đổi khoảng thời gian'`. It works from curated catalogs before building a graph. Open the cited source and tests directly. If a flow is not recognized, start with the [domain map](knowledge/index.md) and scoped `git grep`, then rerun `context --domain DOMAIN_ID`.
4. [Follow the workflow](rules/workflow.md): discover → impact → acceptance and baseline → implementation → verification → review documentation/graph → handoff.
5. [Wiki](wiki/index.md) is the user-facing entrypoint; [technical reference](knowledge/technical-reference.md) points to the engineering contracts. Both describe the checked revision, not an assumed live environment.

Do not restart or probe production to validate a code change. [Safety](rules/safety.md) and [verification](runbooks/verification.md) define when to mark a check blocked. [Recover or transfer a task](runbooks/recovery.md) without any previous chat.
