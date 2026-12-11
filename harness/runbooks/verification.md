# Verification

Use `harness test-plan` plus the actual tests and callers to select targeted checks and regressions. Test logic, contracts and relevant integrations with existing local suites; do not require a remote CI run. Use available approved isolation for test programs that mutate storage, broker or simulators. If an applicable suite requires an unavailable isolated stack, report that check as `BLOCKED`, run the rest, and do not create a lab unless the owner asks. Never weaken test guards. A worktree is not data isolation.

For product changes, use [the deployed UI workflow](feature-delivery.md#7-post-deploy-smoke-and-owner-selected-browser-acceptance) on the exact local commit running at `localhost:8080`. No new tenant, data copy, stack or port is a prerequisite. Reproduce the bug, look for unexpected cases, and record exact build and outcomes. HTTP 200 and build/typecheck are not E2E.

For Harness changes use `python3 -B -m harness refresh`, `python3 -B -m harness verify --profile harness-only` and run relevant routing cases (`python3 -B -m harness.bench.smoke`). The profile verifies Harness, not product behavior. A fresh graph and linked docs are part of a Harness check, not runtime evidence. Use the optional baseline scope audit only for a plan that requests that audit (e.g. the original additive bootstrap).
