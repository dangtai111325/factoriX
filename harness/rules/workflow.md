# Mandatory change workflow

Use this on natural requests, not only when Harness is named. For a question/read-only review stop after evidence; no task branch is needed solely to answer a question.

| Step | Action and evidence |
|---|---|
| 1. Identify | Verify Git root, branch, HEAD and status. Resume an existing task or record an ID and baseline in its own worktree. Check that the product release and test checkout are not confused. |
| 2. Route | Restate the requested behavior. Run `context` with the user's description, open indicated source/test/contract, then trace just enough producers/consumers to locate the change. Unknown dynamic dependencies or missing graph require source fallback. |
| 3. Bound | Write intended outcome, current behavior, non-goals, allowed edits, downstream risks and acceptance criteria. Put target, expected state/data changes, release, rollback, safe cleanup and acceptance in the plan. One owner approval covers these actions across checkpoints; do not re-ask. Scope expansions still require authorization. If behavior/risk is ambiguous, ask one focused question. |
| 4. Baseline | Use `test-plan` plus source review to pick actual test IDs. Run checks only in the approved environment; retain command/result or record `NOT_RUN`/`BLOCKED`. |
| 5. Implement | Smallest change that preserves contract and unrelated UI. Don't edit rules/fixtures to disguise regression. Revisit impact if the diff reaches another subsystem. |
| 6. Verify and audit | Run relevant targeted checks, then regressions; review the diff for semantics, failure, tenant/role, upgrade paths, and deployment effect as applicable. Keep generated data/logs outside Git. |
| 7. Update knowledge | Always record wiki/knowledge/graph decisions. If behavior changes, edit the canonical wiki/docs and affected contract, domain and flow routes. If no user effect, state why. Rebuild the graph and check its freshness rather than updating SQLite manually. |
| 8. Integrate | Commit on the task branch, push normally, wait for required CI/reviews, fix and retest failures, merge using the repository's ordinary merge path; fast-forward the clean canonical VPS checkout to the verified remote main. Never reset someone else's work. |
| 9. Deliver | Release the exact CI-tested merged revision to the **approved target** using its provisioned release path. Verify image identity, health and feature smoke. For Harness/docs-only changes the merged checkout is the delivery target; no application restart. |
| 10. Clean and hand off | Remove only merged task branches, clean task worktree and identified disposable outputs. Keep receipts and rollback material. Report Git SHA, CI, deployed image or justified N/A, post-deploy checks, cleanup and unresolved items. A failed release is not final success. |

See [feature delivery](../runbooks/feature-delivery.md). `BLOCKED` is for external impediments (permissions, branch protection, conflicting user work, unapproved irreversible data changes, or no authorized target), not for waiting for routine step-by-step approval. Resolve in-scope failures and continue. On interruption, resume against actual Git/CI/deployment state; do not deploy twice.

**Risk:** `low` prose or isolated change with no product contract; `standard` behavior/UI with testable regression; `high` API/data schema, authentication/permissions, OT, delivery/replication, reset, migration, secrets, releases. High risk must have named affected contract(s), rollback, rejected alternatives, independent review and approval of the scoped plan. Do not request a second owner review of an unchanged scope unless an external policy actually requires it. See [templates](../templates/task.md).

Before implementation use the [single intake decision card](../runbooks/plan-and-improve.md). Deliver the feature before asking about reusable test/debug/process improvements; those require their own scoped approval.
