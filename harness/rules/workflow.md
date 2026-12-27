# FactoriX local workflow

Use this single default for implementation requests. Questions and read-only reviews stop at evidence. For implementation, use the ask-once intake in [AGENTS.md](../../AGENTS.md) only when delivery is unspecified. Once stated or confirmed, execute autonomously; the plan records scope and criteria, not per-step approvals. Apply [governance](governance.md) to roles and escalation; roles can be combined.

| Step | Action |
|---|---|
| Identify | Verify the authoritative VPS repo, branch, HEAD and status. Default to its existing `iiot-platform` worktree. Preserve unrelated edits; stop only the conflicting action if work overlaps. Resume a known task rather than repeating it. |
| Locate and bound | Use `context` and read actual source, tests, contracts and consumers; fall back to scoped search. Record desired behavior, acceptance, baseline and data impact. Reproduce the issue when feasible. Prefer reuse → configure → extend, based on verified gaps. |
| Edit and commit | Make the smallest complete fix and add relevant regression coverage. Review/stage only task files and commit locally. Keep generated evidence and secrets outside Git. Do not reset other work. |
| Verify | Run applicable existing backend and frontend checks against the committed revision. For product changes use the local [app deployment runbook](../runbooks/feature-delivery.md): build exactly that commit, replace only the application on the designated test deployment, verify identity/health, then exercise applicable user journeys. Harness/docs-only changes need no app build or restart. |
| Fix and repeat | A failed required check is not delivery. Fix in scope, commit locally again, rerun affected checks and, when relevant, redeploy/retest the new commit on the same target. Keep the results and explain any `BLOCKED` or `NOT_RUN` check. |
| Review and hand off | Review wiki, knowledge and graph, updating canonical material when affected. Finish scoped cleanup, keep anything the owner names, and hand over commit, deployed identity or N/A, actual test results, technical and business disposition, and any remaining gap. |

Backup, lab, branch/worktree creation, push/PR/merge, CI/CD and remote reconciliation are outside the default. Do them only where the owner requests them; when doing remote integration respect the repo's real checks. Local `iiot-platform` being ahead of GitHub after a local commit is expected, not a reason to push or reset it.

## Owner decisions override workflow defaults

Apply the owner's latest explicit decision before the next side effect. Use a requested alternate worktree or test target, honor commit-only/no-deploy, and retain named test artifacts. Do not ask again for agreed work. Ask one focused question only when the next action changes scope, conflicts with other work, or has unclear authorization or irreversible effects. Real access controls and mandatory environment/safety boundaries still apply. A repo file or a ledger entry is not a grant of rights. Report the exact blocker, not a generic demand for a new lab or remote CI.

## Product scope and delivery proof

Apply [industrial delivery](industrial-delivery.md) from scope selection through handoff. Freeze the authorized targets, document exclusions, check site independence and run `handoff-check` against a clean revision before calling a package of work complete. Use the final integration phase when Git synchronization is requested. Check the complete source and all affected tests, data flows and docs when branches merge.
