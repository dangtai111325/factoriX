# Feature delivery: build, release, rollback

Companion to [the workflow](../rules/workflow.md) for a change that must reach the running appliance. Development
verification stays isolated ([verification](verification.md)); only the **approved release step** replaces a
production container, inside the plan the owner approved and through the release context that plan names. This
runbook never requires reading environment files, secrets, raw logs or the live database. A docs-only task never
releases by itself; deploying a merged product feature is a separate, explicitly scoped product-release plan.

Paths are the VPS layout: canonical checkout `/srv/dangtai/iiot-platform/repo`, operational Compose directory
`/srv/dangtai/iiot-platform/deploy`, task worktrees under `/srv/dangtai/iiot-platform/worktrees/`.

## 1. One approval, and the permission it does not grant

The owner approves the plan once; that approval covers branch, tests, commit, push, normal merge, VPS
fast-forward, the target release, the smoke and task-owned cleanup. Do not ask again per step. A question, a
draft, a green build or approval of a lab-only run is not a production release. New scope, a different target, an
irreversible data change or deleting a file the owner did not name still needs its own authorization.

Two different things are involved. **Plan approval** is the owner's decision about what may happen. **External
operator permission** is the access the executing context holds (deploy account, registry, host policy). Plan
approval does not provision it, and missing access is a `BLOCKED` external impediment — not a reason to add an
owner step, borrow a session or key, add privileges, open a port or route through another host. If the plan names
a context you already hold, do not insert an owner approval where none is required.

| The plan names | Record it as |
|---|---|
| Release context | the authorized session and account that holds the access |
| Target | project `dangtai-iiot-platform`, profile `application`, service `factorix`, container `factorix-iiot-platform`, and the endpoint recorded in `deploy/README.md` (not restated here) |
| Compose set | `compose.yaml` + `data-link.override.yaml` + the stored `release-<sha>/appliance.override.yaml` |
| Branch and merge | `feature/<task>`, ordinary PR into `main`, required CI jobs green on that head |
| Delivery class | `harness-only`, `app-only` or `migration` |
| Acceptance | the checks in §7 |
| Rollback | previous stored release override + previous image ID |
| Cleanup | task branch, task worktree, build directory |

Report `BLOCKED` instead of improvising when the canonical checkout is dirty or diverged from `origin/main`, a
release tag already exists with another image ID, resolved image and image ID disagree, rollback material is
missing, the undeployed delta contains a migration the plan did not approve, or access is denied.

## 2. Record the choices up front

Before approval, the plan fixes the choices below; changing one later is new scope. The planning companion
[plan and improve](plan-and-improve.md) covers choosing and improving the plan before this delivery runbook starts.

| Choice | Options |
|---|---|
| Workspace | a new task worktree from clean `main` (`open-feature.sh`), or an existing suitable worktree that is clean, on its own branch, based on current `main` and used by nobody else. Never the canonical checkout as the working tree. |
| Release kind | `docs-only` (no build, no restart) or `product release`, including a separate plan that ships already-merged product work. |
| Backup | `no` (default for an app-only release); `yes` naming which targets (PostgreSQL, TDengine, application data), who runs it in the authorized backup context, where it is stored outside Git and `deploy/`, and the restore check. |
| Target | project `dangtai-iiot-platform`, profile `application`, service `factorix`, container `factorix-iiot-platform`, the endpoint recorded in `deploy/README.md`, tag `dangtai/iiot:release-<sha>-vps`. |
| Acceptance target | Use the owner’s standing choice for the current FactoriX test deployment (`localhost:8080`). Ask at intake only if the target changes or an authorization or scope decision is missing; an isolated lab is an alternative, not a prerequisite. Record the URL, account/tenant scope, test coverage and cleanup. See §7. |
| Rollback | previous stored override plus previous image ID, and whether schema compatibility with the previous image is established. |
| Cleanup | task branch, task worktree, build directory; previous release kept as rollback material. |

## 3. Branch, verify, merge, fast-forward

From the clean canonical checkout, create the task worktree and work there:
`sh harness/ops/open-feature.sh <task>` prints the worktree path and refuses a dirty, diverged or already-branched
canonical checkout (see [access](access.md)). Record the task, verify per [verification](verification.md), push
the feature branch and open the pull request. A worktree or CI runner is not a release environment.

Wait for `python-unit`, `web-build` and `storage-integration` on the **exact** head, fix and retest failures, and
merge through the repository's ordinary merge path. No admin bypass, no force push, no reset of anyone's work; a
green run on another commit is not a receipt for this one.

```sh
cd /srv/dangtai/iiot-platform/repo
test -z "$(git status --porcelain)" || { echo 'canonical checkout is dirty'; exit 1; }
git fetch --no-tags origin main
git merge --ff-only origin/main
git rev-parse HEAD
```

A non-fast-forward means `main` or the checkout moved: stop and reconcile. Do not reset, rebase or clean.

## 4. Classify the undeployed delta

```sh
set -eu
base=/srv/dangtai/iiot-platform
repo=$base/repo
deploy=$base/deploy
cid=factorix-iiot-platform
project=dangtai-iiot-platform
merged=$(git -C "$repo" rev-parse HEAD)
sha=$(git -C "$repo" rev-parse --short "$merged")
tag=dangtai/iiot:release-$sha-vps
previous_id=$(docker inspect --format '{{.Image}}' "$cid")
running_sha=$(docker image inspect "$previous_id" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
test -n "$running_sha" || { echo 'running image carries no revision label'; exit 1; }
```

Run §4–§8 in one release shell so these variables carry over.

The range `running_sha..merged` is the **whole undeployed delta**: your change plus every feature merged after the
running image and not yet released. Name those in the plan and acceptance instead of assuming only your diff
ships. Classify with `git diff --name-only "$running_sha".."$merged"`:

| Delta | Decision |
|---|---|
| only `harness/**` and approved Markdown | `harness-only`: the merged checkout is the delivery. Verify it, report Docker N/A, no build and no restart. It never releases, covers or drags along an unrelated product backlog; that needs its own plan. |
| product paths, and nothing under `apps/center/migrations` or `apps/center/alembic.ini` | `app-only`: continue with §5. |
| any migration file, including revisions merged by someone else since `running_sha` | `migration`: `infrastructure/docker/entrypoint.sh` always runs `alembic upgrade head`, so this needs its approved backup and rollback step; otherwise stop. |

A separately approved **product release** is allowed even when the current task changed only docs. If the owner
scopes one — for example to deploy the already-merged P&ID Dashboard — treat it as its own plan: build and deploy
the merged `main` SHA, name the merged feature set it ships and the acceptance for each, and classify the whole
`running_sha..merged` delta, because every undeployed merged feature enters that image. Never use a docs task as
cover for unrelated merged work, and never edit product code just to make a release deliverable.

Backups are not a default release step: `pg_dump`/`taosdump` run only when the plan chose a backup or covers a
migration or another irreversible change, are executed by the owner in the authorized backup context, and never
land in Git, a worktree or `deploy/`. Identities come from Git and image metadata only. Never hand-edit a
revision, label, tag or `alembic_version` to make them agree; a mismatch is a stop condition, and asking the
owner to patch one is the same violation.

## 5. Build the exact merged revision

`git archive` of the merged commit only: no untracked file, `.env`, secret or local edit enters the context. One
immutable tag per revision; a rebuild never overwrites one.

```sh
if docker image inspect "$tag" >/dev/null 2>&1; then echo "tag already exists: $tag"; exit 1; fi
work=$(mktemp -d "/tmp/factorix-build-$sha.XXXXXX")
git -C "$repo" archive --format=tar "$merged" | tar -x -C "$work"
test -f "$work/Dockerfile"
docker build --platform linux/amd64 \
  --label "org.opencontainers.image.revision=$merged" \
  --tag "$tag" "$work"
candidate_id=$(docker image inspect "$tag" --format '{{.Id}}')
test "$(docker image inspect "$candidate_id" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')" = "$merged"
```

Record `$merged`, `$tag`, `$candidate_id` and the time. The label is the only revision identity. If a registry or
dependency fetch fails, report `BLOCKED`; do not weaken TLS, signatures or package pins.

## 6. Deploy only the application service

`deploy/README.md` records the current Compose set, endpoint and stored commands; it, not this file, is the
operator entry point on the host. The repository's `docker-compose.yml` describes a development appliance and is
never used here. Confirm the previous release's rollback material before replacing anything:

```sh
set -eu
cd "$deploy"
previous_override=release-5bb8200/appliance.override.yaml   # the path deploy/README.md records as current
test -f "$previous_override"
previous_tag=$(sed -n 's/^ *image: *//p' "$previous_override")
test "$(docker image inspect "$previous_tag" --format '{{.Id}}')" = "$previous_id"
```

A mismatch means there is no faithful rollback: stop before deploying.

Write this release's override once, verify the resolved target service image, then deploy through it:

```sh
if [ -e "release-$sha/appliance.override.yaml" ]; then echo 'override already exists'; exit 1; fi
install -d -m 0755 "release-$sha"
printf 'services:\n  factorix:\n    image: %s\n' "$tag" \
  | install -m 0644 /dev/stdin "release-$sha/appliance.override.yaml"

compose() {
  docker compose -p "$project" --profile application \
    -f compose.yaml -f data-link.override.yaml \
    -f "release-$sha/appliance.override.yaml" "$@"
}

compose config --quiet
resolved=$(compose config --format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["factorix"]["image"])')
test "$resolved" = "$tag" || { echo "resolved image mismatch: $resolved"; exit 1; }
```

Record the read-only baseline the smoke will compare against. Then replace only the application container:

```sh
compose up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 120 factorix
test "$(docker inspect --format '{{.Image}}' "$cid")" = "$candidate_id"
```

Scope is one service: no `down`, no `-v`, no project-wide `up`, no prune, no PostgreSQL/RabbitMQ/TDengine
recreation, and no change to the project, networks, volumes or the endpoint recorded in `deploy/README.md`. A
non-zero `up`, an unhealthy container or an image-ID mismatch is a failed release: roll back (§8), and read
[recovery](recovery.md) only if the rollback path is unclear. A mismatch is never fixed by retagging, rebuilding
the same tag, editing the override or lowering a check.

## 7. Post-deploy smoke and owner-selected browser acceptance

Smoke still verifies the deployed image, health and read-only entry points. A green smoke is not a passed user
journey. Before approval, ask where to run any browser test that writes, unless the owner already chose:

- **A — Current deployment designated as a test instance.** The owner chose this mode for the current FactoriX test deployment
  at `localhost:8080`. Verify it serves the expected build; do not create a new environment, IP or port. Verify
  backend logic and integration separately with the existing suites and CI. Use normal application permissions and reuse existing
  data as inputs instead of provisioning another dataset; no extra worktree, stack or database copy is needed for this acceptance. Through
  the UI, act as a real user and a strict tester. Inventory and exercise all applicable UI/UX flows and controls
  in scope: e.g. create, edit, drag/connect, import, validate, save, reopen, publish and delete when supported on
  test-created objects. Design the toughest plausible cases, not just those in the request: empty and limit
  values, duplicates, rapid repeated clicks, unusual action order, cancel/back, refresh mid-flow and, when
  relevant, the same test object in two tabs. Inspect every applicable detail: labels, layout, keyboard/focus,
  feedback, loading/empty/error states, button states, and what is saved, restored or published. Use ordinary
  user actions within the approved scope; these are not load tests. Record expected and observed results and
  `PASS`, `FAIL`, `BLOCKED` or `NOT_RUN` for each case; explain any coverage gap.
  Record unique names and IDs as objects are created. By default, at the end (including on test failure),
  remove the objects created by the test through the UI or documented application workflow and verify removal.
  Before deleting, apply the owner's latest instructions: skip items they asked to keep, or stop all cleanup
  if they asked to pause it. Record intentionally retained names and IDs separately from cleanup failures.
- **B — Isolated lab.** Use the lab named in the approved plan for the full writing journey. On an instance
  serving actual operational workloads, post-deploy smoke remains read-only; do not reclassify it based on a
  port number, convenient credentials or a test tenant alone.

In either mode, leave pre-existing objects unchanged by default. If the owner explicitly asks for a change to
an existing test object, record which object, the allowed operation and any restore expectation before acting;
that object does not become eligible for routine cleanup. Do not use a telemetry reset, bulk deletion, live OT
commissioning, raw database access, or an irreversible external side effect as routine acceptance. If a test
cannot clean up an object normally, record its ID and reason; do not erase audit history or claim full cleanup.
The owner's choice scopes the task; it does not override environment boundaries or permission checks. If access
fails, report the precise blocker instead of silently switching targets or asking the owner for a dashboard name
that would only enable read-only smoke.

| Check | Evidence |
|---|---|
| Live | `docker exec "$cid" curl -fsS http://127.0.0.1:8080/health/live` returns live |
| Ready | the same call to `/health/ready` returns ready with the expected role; add `?verbose=1` only if the plan wants process health |
| Identity | `docker inspect` shows the container image ID equal to `$candidate_id` and the label equal to `$merged` |
| Feature | the changed feature's read-only page or endpoint, for the known test tenant, behaves as the plan's acceptance says and is unchanged for other tenants |

A regression or an unexplained failure means the release is not accepted: capture the observation, roll back and
report the failed condition. Do not debug by mutating live data.

## 8. Persist, then roll back if needed

The override from §6 is the immutable record. Make it current for the next invocation by updating the two stored
commands in `deploy/README.md` so they name `release-$sha/appliance.override.yaml`. Both are operational files
outside Git: change them only inside the authorized release session, never from a repository task, and never
rewrite `compose.yaml`'s default image per release. Keep the previous release directory until its acceptance
window closes.

```sh
set -eu
cd "$deploy"
previous_resolved=$(docker compose -p "$project" --profile application \
  -f compose.yaml -f data-link.override.yaml -f "$previous_override" config --format json \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["factorix"]["image"])')
test "$previous_resolved" = "$previous_tag" || { echo "previous release mismatch: $previous_resolved"; exit 1; }
docker compose -p "$project" --profile application \
  -f compose.yaml -f data-link.override.yaml -f "$previous_override" \
  up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 120 factorix
test "$(docker inspect --format '{{.Image}}' "$cid")" = "$previous_id"
```

Then repeat §7. If the failed release already ran `alembic upgrade head`, the schema stays ahead of the image:
roll back the image only when the plan established that the applied revisions are compatible with the previous
code; otherwise stop and use [recovery](recovery.md). Never `down -v`, restore or overwrite the live database as
an improvised rollback, and never remove volumes or the previous image. A rolled-back release is not a delivery.

## 9. Scoped cleanup and handoff

For an integrated delivery, clean Git worktrees and branches only after the merge and the release outcome are
verified. For local-only delivery, keep the review worktree. Other task-owned disposable outputs are cleaned
by default after verification, subject to the owner's latest instructions. Before cleanup, exclude retained
items from the deletion list; report each retained item, why it was kept and where to find it. Do not report
unremoved items still in cleanup scope as cleared. Never touch another branch, worktree, image or container.

| Item | Condition | Action |
|---|---|---|
| build context | the image exists | `rm -rf "$work"` (the §5 path only) |
| task worktree | clean, tip unchanged since handoff, nobody working in it | `git -C "$repo" worktree remove /srv/dangtai/iiot-platform/worktrees/<task>` |
| local branch | merged into `origin/main` | `git -C "$repo" branch -d feature/<task>` |
| remote branch | ancestor of `origin/main`, task-owned, no open PR depends on it, no concurrent push | `git -C "$repo" push origin --delete feature/<task>` |

Keep receipts (handoff, CI URL, image ID, override) and rollback material. Never `git clean`, forced reset,
`worktree prune`, `docker prune`, `down -v`, or delete a previous release as cleanup. If a condition is not met,
leave the item and report it.

Handoff records: branch and commits, CI URL/status for the merged head, merged SHA, synchronized VPS SHA, release
tag and image ID, override path, delivery class with its diff evidence, smoke results against the baseline,
rollback result, cleanup performed or deliberately kept, and anything not tested. For a `harness-only` change:
the verified merged checkout and "Docker N/A, no restart". Keep a failed or blocked stage visible; a merge or a
green build alone is not a product release.

Optional: `python3 -B -m harness delivery status TASK_ID` prints the evidence already recorded for that revision.
It reads local records only, performs no action and grants no authorization.
