# FactoriX — engineering instructions

Start with [Harness](harness/START_HERE.md). The authoritative checkout is
`/srv/dangtai/iiot-platform/repo` on the VPS; do not use a Windows mirror.
A read-only question or a request for a plan does not authorize code changes.

## Default workflow (VPS iiot-platform, local-first)

For an implementation task, the default path is:
identify source, contracts and impact → edit the existing VPS `iiot-platform` worktree →
commit locally → run relevant local tests → for product changes, build that
exact local commit, deploy only the app to each selected test installation using its verified endpoint and exercise the changed UI journeys → fix and repeat if
needed → clean up task-created test items and hand off.

Harness/docs-only changes and commit-only/no-deploy requests do not build or
restart the application.

## Confirm before changing the default

For an implementation request that does not already specify how to deliver,
inspect read-only as needed and ask **once** before editing:

> Dùng quy trình mặc định (sửa và commit local trên `iiot-platform` VPS, deploy & test
> các bản thử đã chọn nếu đổi ứng dụng), hay anh có thay đổi nào ngoài mặc
> định không (nhánh/worktree riêng, không deploy hoặc dùng lab, backup,
> push/PR/CI/merge GitHub, hay giữ lại đồ thử)?

- If the owner already stated the route, proceed without asking again.
- If the owner wants changes outside the default, discuss and confirm only those
  items before side effects; keep unchanged items at their defaults.
- Once confirmed, execute autonomously within scope without routine step-by-step
  approvals. Do not infer a later step (such as PR, merge, sync or redeploy)
  from an earlier one. The owner's latest explicit scope wins over defaults.

Follow [workflow](harness/rules/workflow.md), [governance](harness/rules/governance.md),
[verification](harness/runbooks/verification.md), [deployment](harness/runbooks/feature-delivery.md)
and [safety](harness/rules/safety.md). Protect existing work and data, respect
real permissions, review affected wiki/knowledge/graph, distinguish verification,
technical readiness and owner business acceptance, and report exact revision,
observed results, cleanup and remaining blockers.

## Industrial product and delivery

Apply the [industrial delivery rules](harness/rules/industrial-delivery.md) in every implementation. Keep product logic, examples and tests independent of a particular customer or demonstration. Record the agreed scope and target inventory outside source control. Reconcile Git, running identities, tests, cleanup, architecture and documentation before claiming full delivery. Honor the owner's explicit exceptions for packaging or other delivery channels.
