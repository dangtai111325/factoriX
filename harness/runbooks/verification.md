# Verification

Use `harness test-plan` plus the actual tests and callers to select targeted checks and regressions. Test logic, contracts and relevant integrations with existing local suites; do not require a remote CI run. Use available approved isolation for test programs that mutate storage, broker or simulators. If an applicable suite requires an unavailable isolated stack, report that check as `BLOCKED`, run the rest, and do not create a lab unless the owner asks. Never weaken test guards. A worktree is not data isolation.

For product changes, use [the deployed UI workflow](feature-delivery.md#7-post-deploy-smoke-and-owner-selected-browser-acceptance) on the exact local commit running on each selected installation at its verified endpoint. No new tenant, data copy, stack or port is a prerequisite. Reproduce the bug, look for unexpected cases, and record exact build and outcomes. HTTP 200 and build/typecheck are not E2E.

For Harness changes use `python3 -B -m harness refresh`, `python3 -B -m harness verify --profile harness-only` and run relevant routing cases (`python3 -B -m harness.bench.smoke`). The profile verifies Harness, not product behavior. A fresh graph and linked docs are part of a Harness check, not runtime evidence. Use the optional baseline scope audit only for a plan that requests that audit (e.g. the original additive bootstrap).

## Evidence and acceptance

Identify the relevant layer: unit tests cover bounded logic, contract tests cross-boundary behavior, integration tests collaborating components, E2E full user journeys, performance measured workload, security the relevant controls and UAT the business outcome. Report scope and exact revision per check; a screenshot or health result does not establish unrelated behavior.

- `PASS`: observed criterion met; `FAIL`: observed criterion not met.
- `PARTIAL`: name both verified and remaining scope; `NOT_RUN`: never executed.
- `BLOCKED`: exact dependency/access failure and a safe next step if known.
- `NOT_APPLICABLE`: genuine scope exclusion with reason, not unavailable tooling.
- `SKIP`: legacy compatibility, not a passing required check. Preserve the docs-only product-test exception and explain actual skipped coverage.

Use `firsthand`, `independently_reviewed`, `reported` or `unknown` for provenance, with sanitized evidence and observed revision/time where known. Do not upgrade reported evidence to firsthand. Required checks must pass; exceptions to scope must be explicit, not manufactured after failure. Verification, authorized technical disposition and owner business acceptance are separate; see [governance](../rules/governance.md).

## Required release jobs

The Linux release, recovery, listener and Windows contract jobs validate pytest exit status and JUnit evidence using `tests/required_report.py`. A missing or empty report, a skipped case, a failure, an error or a missing required test blocks that job. The Linux release command delegates the three Windows test modules to the Windows job and the entrypoint module to the container mounted at `/opt/factorix`. Check all of the jobs on the same SHA. A local user without the Windows file symlink privilege must record that limitation and use an authorized Windows runner for the outstanding case. A hard link test is a separate assertion.

Keep the platform-specific XML artifacts and the native Windows Bootstrap test log with the revision. Native host discovery and child-process cancellation need Windows even after a successful Linux build. These CI checks neither publish a release nor authorize deployment.

## Separate test results from operational readiness

For a distributed change follow [Edge and Center acceptance](edge-center-acceptance.md). Attach the exact SHA, image, roles, UTC interval, prerequisites, action, expected and observed result, metric definition, test counts and redacted evidence. Use PASS, FAIL, PARTIAL, BLOCKED, NOT_RUN or NOT_APPLICABLE per check. Record readiness, rollback image, cleanup and missing checks separately. A skipped isolated test, a green unit suite and a successful deployment each describe different evidence.
