# FactoriX — engineering instructions

Start with [Harness](harness/START_HERE.md) for any FactoriX change. Work in the authoritative VPS checkout, not a Windows mirror.

For an actionable request, follow the [local workflow](harness/rules/workflow.md): identify source and impact → edit the existing VPS `main` worktree → commit locally → verify → for product changes deploy the exact commit to the designated test instance at `localhost:8080` and test the changed journeys → fix and repeat if needed → clean up and hand off. For Harness/docs-only changes, verify the checkout; do not restart the application. A read-only question does not start a change task.

A clear request is enough to start; do not require a separate approval ritual. The owner's latest explicit scope wins over workflow defaults. Backup, a lab, a new branch/worktree, push, PR, CI/CD and remote integration are opt-in, only when the plan requests them. If the owner says commit only or no deploy, stop at verified local delivery.

Protect existing work and data, use real permissions, and follow [safety](harness/rules/safety.md). Review wiki, engineering knowledge and graph for affected behavior before handoff. Report exactly what ran, on which revision, and what is still blocked.
