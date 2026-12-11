# Resume, move or rebuild

On the same VPS worktree `python3 -B -m harness status` lists task IDs. Run `python3 -B -m harness task resume TASK_ID`; if `reconcile_required` is true, compare recorded HEAD/diff with `git status` and `git diff`, identify who changed it, then record a new checkpoint. Do not overwrite work. `handoff --task TASK_ID` prints the private task record; redact before sharing or committing.

On another worktree use the approved [handoff format](../templates/handoff.md) and inspect the exact branch/commit. Don't copy a cache to make it appear fresh. The index is disposable; use the toolchain to rebuild, not to remove the whole state directory. A stale or corrupt index does not prevent using the curated domain map and `git grep`. A task record is not disposable cache. No previous chat is required.

For an approved feature, resume the original delivery scope; do not ask again merely because a session changed. Reconcile the branch/PR CI, merged SHA, canonical VPS SHA, running image and smoke evidence before deciding the **next unfinished step**. An absent cleanup or deployment receipt is unknown, not success. If the target changed or the authenticated release channel is unavailable, preserve the task, report that exact blocker and keep production untouched. See [feature delivery](feature-delivery.md).
