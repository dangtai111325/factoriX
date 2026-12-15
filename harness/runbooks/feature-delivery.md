# Deliver a local commit on the existing 8080 test instance

For an ordinary product change, the owner has selected the current FactoriX test installation at `localhost:8080`. Edit the existing authoritative VPS `main`, commit and verify locally, then build/deploy the exact commit there. This is **not** a GitHub release: no new branch, worktree, backup, lab, push, PR or CI/CD is required. If the owner requests no deploy, stop after local checks; a docs/Harness-only task never restarts the app. An actual business-serving instance is not covered by this standing test choice.

## Build and replace only the application

1. Use the authorized release context. The current compose files, endpoint and previous release override are documented by the operator in `/srv/dangtai/iiot-platform/deploy/README.md`. Confirm this is the designated test installation, not a different container/port that happens to be called `8080`. Resolve the Compose project/profile/service from that operating path (`dangtai-iiot-platform`, `application`, `factorix`). Do not use the development Compose file in the repo for this installation.
2. Record the committed SHA, current app image ID/revision label and the override for that image, plus the last accepted override. On a retry, the running healthy-but-not-accepted image may differ from the last accepted one: reconcile the running ID against the immutable override created by the prior attempt, not by changing the accepted pointer. Compare the **whole** difference from running image SHA to candidate (`git diff --name-only RUNNING_SHA HEAD`); there may be earlier local commits that are not running. Do not ship unrelated/unapproved changes. The app entrypoint can apply Alembic migrations: if an undeclared migration or irreversible change appears, resolve its scope and recovery before changing the app. A new dump is not a routine prerequisite.
3. Verify the last accepted override resolves to its recorded known-good image and keep it as the app fallback. Keep the previous attempt’s image/override until the new attempt is verified. From the chosen VPS checkout, build using `git archive` of the **local commit** into a task-owned build directory. Tag the image uniquely by revision and label it `org.opencontainers.image.revision=<full SHA>`; verify and record ID/label. Do not include untracked files, local edits or `.env`, overwrite a tag, or relabel a mismatched build.
4. In the authorized deploy directory, create the app-only override for that image. Resolve it using the existing operational Compose set (`compose.yaml`, `data-link.override.yaml`, release override) and verify the target image. Replace only `factorix` using the stored release procedure (`up -d --no-deps --no-build --pull never --force-recreate --wait`). Keep existing data services, volumes, networks and endpoint. Do not use `down`/`-v` or recreate dependencies.
5. Verify the running app image ID and its full SHA match the candidate. Check `/health/live` and `/health/ready`, then a simple read-only feature smoke. Proceed to browser acceptance only on the right build. If the app is unhealthy, fails to start or image identity is wrong, record the failure and use the verified last accepted app override when schema compatibility permits; verify rollback, never improvise by resetting data. Do not mark a rollback as delivery. A tool/login blocker is not a product regression. If the app is healthy but a feature case fails, keep enough evidence, fix and retry on a new local commit; do not automatically restart or roll back just because a browser test is blocked.
6. Once accepted, record the active override using the existing operational documentation in the authorized release context. Keep the previous app image/override for rollback. Do not rewrite the base Compose configuration as part of an app release.

## 7. Post-deploy smoke and owner-selected browser acceptance

On the designated `localhost:8080`, use the normal account and existing data as input. Do not add another lab, tenant, database copy, IP or port. A green smoke is not E2E. Act as a real user and strict tester on the exact running commit:

- Exercise all UI/UX flows and controls applicable to the change: create, edit, drag/connect, import, validate, save, reopen, publish and delete when supported. Verify persisted state and what users actually see.
- Invent the toughest plausible user cases: empty/limit values, duplicates, rapid repeated clicks, unusual ordering, cancel/back, reload mid-flow and two tabs where relevant. Inspect labels, layout, keyboard/focus, feedback, loading/empty/error states and button states. This is not a load test.
- Record steps, expected, observed and `PASS`, `FAIL`, `BLOCKED` or `NOT_RUN` for each case. If a required case fails, fix in scope, commit, verify the new revision locally and redeploy/retest it on the same instance. Do not claim the previous build proves the fix.
- Preserve existing objects by default. Before editing a pre-existing test object at the owner's request, record which object, operation and restore expectation. Do not perform telemetry resets, bulk deletion, live OT actions or direct DB edits as routine acceptance.
- Track names/IDs created by the test. By default remove those objects through the app even if testing fails, and verify removal (clean up before losing access to that build when possible). Honor instructions to keep/pause cleanup, recording what is retained; report objects that could not be cleaned up separately. Do not erase audit history.

If permissions, a tool, or environment identity prevents a step, state the exact blocker and keep doing the approved checks that are available. Do not silently switch targets. If a different test target is requested, use that target only within the stated scope; on a business-serving instance keep routine smoke read-only.

## Handoff and opt-in work

Report the local SHA, build/image ID on `8080` or why it was not changed, relevant automated and browser outcomes, cleanup/retention and any blocker. Preserve the checkout and commit for review. Remove only identified task-owned disposable output, never other work or rollback material.

When the owner explicitly adds backup, a lab/worktree, push, PR or remote CI/release, record that in the task and use the applicable authorized process and required repository checks. Those steps are not prerequisites for this local flow and cannot be inferred from it. A local `main` ahead of GitHub is normal; review exactly what would be published before any later approved push. For an interruption see [recovery](recovery.md).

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
