# FactoriX — engineering instructions

These rules apply to **every FactoriX request**, including a plain feature, fix, deletion, or review request that does not mention Harness.

1. Read [harness/START_HERE.md](harness/START_HERE.md) first. The authoritative development checkout is on the VPS; never substitute a Windows/local mirror. Verify repo, revision, worktree and existing task before editing.
2. Follow [the workflow](harness/rules/workflow.md) and [safety rules](harness/rules/safety.md). Route the request by behavior using `python3 -B -m harness context`, or the documented source fallback. Read the actual sources, contracts and tests; expand discovery when a dependency is unresolved.
3. Keep scope explicit. Use a separate worktree, record baseline/impact, verify changes, and review the diff. Propose one delivery plan naming the target, acceptance and rollback. The owner's approval of that end-to-end plan authorizes its worktree, tests, commit, branch push, normal merge, VPS fast-forward, target release, smoke and task-owned cleanup together. Continue without asking at each step. A question, draft or lab-only approval is not a production release. See [feature delivery](harness/runbooks/feature-delivery.md).
4. Before handoff, review wiki, engineering knowledge and graph, updating the canonical material when behavior changes. Record evidence and anything not tested. Never report an unrun test as passed.

5. At intake, present the [worktree, backup, delivery and user-experience choices](harness/runbooks/plan-and-improve.md) together. After delivery, propose reusable Harness improvements with exact scope; change process rules only for the items the owner approves.
