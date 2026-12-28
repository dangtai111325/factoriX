# Deliver a local commit on the selected test installations

Read target roles, addresses and ports from the owner-approved inventory. Exercise every selected installation, including standalone sites. Confirm each role, installation UUID, project, application container and dependencies. Keep simulation services separate. Respect a request for a narrower scope or no deployment.

## Build and replace only the application

1. Record the full candidate and running Git revisions, image IDs, current schema, health, endpoints, mounts, networks, aliases and managed status for each site. Review all changes between revisions. Keep credentials and resolved Compose secrets out of evidence.
2. Build an immutable image from a clean archive of the local commit. Verify the full OCI revision label against the archive and the served identity. Retain a verified fallback compatible with the planned schema.
3. Follow [Edge and Center acceptance](edge-center-acceptance.md). For an Agent-managed installation, preserve the original registered container identity for a reversible trial. An arbitrary Compose recreation can invalidate that identity. Restore the exact registered installation before an update. Never edit the journal to force a match. Use the [signed update flow](ota-release.md) for permanent changes.
4. Change one application at a time. Verify graceful stop, a single collector, healthy dependencies, live telemetry, backlog recovery and the expected build before continuing. If a check fails, restore the known working installation where safe and record the failure. After durable update commit intent, follow the recovery journal.

## 7. Post-deploy smoke and owner-selected browser acceptance

On each selected installation, use the normal account and existing data as input. Do not add another lab, tenant, database copy, IP or port. A green smoke is not E2E. Act as a real user and strict tester on the exact running commit:

- Exercise all UI/UX flows and controls applicable to the change: create, edit, drag/connect, import, validate, save, reopen, publish and delete when supported. Verify persisted state and what users actually see.
- Invent the toughest plausible user cases: empty/limit values, duplicates, rapid repeated clicks, unusual ordering, cancel/back, reload mid-flow and two tabs where relevant. Inspect labels, layout, keyboard/focus, feedback, loading/empty/error states and button states. This is not a load test.
- Record steps, expected, observed and `PASS`, `FAIL`, `BLOCKED` or `NOT_RUN` for each case. If a required case fails, fix in scope, commit, verify the new revision locally and redeploy/retest it on the same instance. Do not claim the previous build proves the fix.
- Preserve existing objects by default. Before editing a pre-existing test object at the owner's request, record which object, operation and restore expectation. Do not perform telemetry resets, bulk deletion, live OT actions or direct DB edits as routine acceptance.
- Track names/IDs created by the test. By default remove those objects through the app even if testing fails, and verify removal (clean up before losing access to that build when possible). Honor instructions to keep/pause cleanup, recording what is retained; report objects that could not be cleaned up separately. Do not erase audit history.

If permissions, a tool, or environment identity prevents a step, state the exact blocker and keep doing the approved checks that are available. Do not silently switch targets. If a different test target is requested, use that target only within the stated scope; on a business-serving instance keep routine smoke read-only.

## Handoff and opt-in work

Report the local SHA, build/image ID on each selected installation or why it was not changed, relevant automated and browser outcomes, cleanup/retention and any blocker. Preserve the checkout and commit for review. Remove only identified task-owned disposable output, never other work or rollback material.

When the owner explicitly adds backup, a lab/worktree, push, PR or remote CI/release, record that in the task and use the applicable authorized process and required repository checks. Those steps are not prerequisites for this local flow and cannot be inferred from it. A local `iiot-platform` ahead of GitHub is normal; review exactly what would be published before any later approved push. For an interruption see [recovery](recovery.md).

## Evidence and disposition

| Stage | Record the observed facts |
|---|---|
| Preflight | Checkout, branch, base and candidate SHA; test target; running image and SHA; full running-to-candidate difference, data/config and migration risks; last accepted override |
| Build | Committed source, image ID/digest and revision label; build inputs and package checksum only if applicable |
| Deploy | Intended and actual target/service, actual image ID and served SHA, release override; permitted migration/config observations or unknown with reason |
| Health | Liveness, readiness and correct image identity, separately from UI acceptance |
| Browser | Case ID, steps, expected/observed outcome, revision, evidence reference; normal app permissions |
| Recovery | Reason, compatible known-good override, restored image and health, residual effects; rollback is not candidate PASS |
| Cleanup | Created/deleted/retained object IDs, verified removals and unexpected residuals |
| Handoff | Distinguish `tested_product_sha` and `final_source_sha` if a follow-up docs commit changed HEAD; evidence scope, technical/business disposition and next action |

A single sanitized receipt is enough for small changes. Store private evidence outside Git; reference operating deployment documentation rather than copying it. Do not query secrets or a database just to fill an optional field, or restart a tested app just to align a report with a docs-only commit.

The optional ledger records only evidence the caller actually observed or attributed. It does not run this procedure or grant authority. These examples use placeholders and are not deployment commands:

```sh
python3 -B -m harness delivery plan "$TASK" --worktree existing --target local-deploy --backup none   --scope "$SCOPE" --approved-by "$OWNER" --approval-ref "$AUTHORITY_REF"
python3 -B -m harness delivery record "$TASK" local --status PASS --source "$CHECK_REF"   --set revision="$SHA" --set check="$CHECK" --set observed="$OBSERVED"
python3 -B -m harness delivery record "$TASK" build --status PASS --source "$BUILD_REF"   --set revision="$SHA" --set image_id="$IMAGE" --set image_revision="$IMAGE_SHA"
python3 -B -m harness delivery record "$TASK" deploy --status PASS --source "$DEPLOY_REF"   --set revision="$SHA" --set environment="$TARGET" --set service="$SERVICE"   --set image_id="$IMAGE" --set image_revision="$IMAGE_SHA" --set running_image_id="$RUNNING_IMAGE"   --set running_revision="$RUNNING_SHA" --set previous_accepted_ref="$PREVIOUS" --set release_override_ref="$OVERRIDE"
python3 -B -m harness delivery record "$TASK" postdeploy --status PASS --source "$BROWSER_REF"   --set revision="$SHA" --set image_id="$IMAGE" --set environment="$TARGET"   --set check="$CHECK" --set observed="$OBSERVED" --set health=PASS --set browser=PASS
python3 -B -m harness delivery record "$TASK" cleanup --status PASS --source "$CLEANUP_REF"   --set scope="$CLEANUP_SCOPE" --set residual=none
python3 -B -m harness delivery status "$TASK"
```

Use non-passing statuses with a note when checks fail or are blocked. `browser=NOT_APPLICABLE` needs explicit scope rationale and evidence of the applicable alternative verification; unavailable browser access is `BLOCKED`, not N/A. An approved keep item can be reported separately from unfulfilled cleanup. Complete evidence is not technical acceptance, owner approval or task closure.
