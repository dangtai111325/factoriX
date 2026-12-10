# Mandatory change workflow

Use this on natural requests, not only when Harness is named. For a question/read-only review stop after evidence; no task branch is needed solely to answer a question.

| Step | Action and evidence |
|---|---|
| 1. Identify | Verify Git root, branch, HEAD and status. Resume an existing task or record an ID and baseline in its own worktree. Check that the product release and test checkout are not confused. |
| 2. Route | Restate the requested behavior. Run `context` with the user's description, open indicated source/test/contract, then trace just enough producers/consumers to locate the change. Unknown dynamic dependencies or missing graph require source fallback. |
| 3. Bound | Write intended outcome, current behavior, non-goals, allowed edits, downstream risks and acceptance criteria. Deletion or release requires separate valid authorization. If behavior/risk is ambiguous, ask one focused question. |
| 4. Baseline | Use `test-plan` plus source review to pick actual test IDs. Run checks only in the approved environment; retain command/result or record `NOT_RUN`/`BLOCKED`. |
| 5. Implement | Smallest change that preserves contract and unrelated UI. Don't edit rules/fixtures to disguise regression. Revisit impact if the diff reaches another subsystem. |
| 6. Verify and audit | Run relevant targeted checks, then regressions; review the diff for semantics, failure, tenant/role, upgrade paths, and deployment effect as applicable. Keep generated data/logs outside Git. |
| 7. Update knowledge | Always record wiki/knowledge/graph decisions. If behavior changes, edit the canonical wiki/docs and affected contract, domain and flow routes. If no user effect, state why. Rebuild the graph and check its freshness rather than updating SQLite manually. |
| 8. Handoff | Record head, diff, discovered source, evidence, unknowns, reviewer and next action. Standard/high risk needs maintainer approval. Commit, push, merge and release are distinct actions. Never publish or release merely because a check passed. |

**Risk:** `low` prose or isolated change with no product contract; `standard` behavior/UI with testable regression; `high` API/data schema, authentication/permissions, OT, delivery/replication, reset, migration, secrets, releases. High risk must have named affected contract(s), rollback, rejected alternatives, independent review and approval. See [templates](../templates/task.md).
