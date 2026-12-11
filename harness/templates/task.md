# Task record

Record request and desired behavior; worktree and baseline; observed current behavior; primary and affected domains; source evidence; explicit non-goals; allowed paths; acceptance criteria; baseline and post-change checks with status and revision; risk and rollback; wiki/knowledge/graph decisions; next action. Record blockers instead of editing unrelated files to make checks pass.

Approval scope: product or Harness-only; base/merge target; allowed deployment environment and service; isolated test target; post-release acceptance; rollback and data impact; task-owned cleanup. Record approval once from the real owner conversation (reference only, no secrets). No routine checkpoint re-approval. Record the latest owner changes (including local-only, cleanup pause and named items to retain) and reflect them in the handoff.

Intake choices: worktree (new/reuse + path), backup (none/PG/TD/both/other + reason), rollout target, acceptance target (owner-designated current test deployment vs isolated lab, exact URL and account scope), applicable UI flows + expected results and per-case outcomes, created test object inventory and verified cleanup. A recommendation is not a decision; carry forward the owner’s actual answer.

Fast or full route: required checks vs optional checks, why; independent user journeys, pass/fail oracles; preflight access and initial inventory; final worktree/branch/temp reconciliation.
