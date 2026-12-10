# FactoriX — engineering instructions

These rules apply to **every FactoriX request**, including a plain feature, fix, deletion, or review request that does not mention Harness.

1. Read [harness/START_HERE.md](harness/START_HERE.md) first. The authoritative development checkout is on the VPS; never substitute a Windows/local mirror. Verify repo, revision, worktree and existing task before editing.
2. Follow [the workflow](harness/rules/workflow.md) and [safety rules](harness/rules/safety.md). Route the request by behavior using `python3 -B -m harness context`, or the documented source fallback. Read the actual sources, contracts and tests; expand discovery when a dependency is unresolved.
3. Keep scope explicit. Use a separate worktree, record baseline/impact, verify changes, and review the diff. Deletions, push, merge and production release require the owner's authorization; an ordinary feature request is not production authorization.
4. Before handoff, review wiki, engineering knowledge and graph, updating the canonical material when behavior changes. Record evidence and anything not tested. Never report an unrun test as passed.
