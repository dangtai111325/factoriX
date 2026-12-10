# Resume, move or rebuild

On the same VPS worktree `python3 -B -m harness status` lists task IDs. Run `python3 -B -m harness task resume TASK_ID`; if `reconcile_required` is true, compare recorded HEAD/diff with `git status` and `git diff`, identify who changed it, then record a new checkpoint. Do not overwrite work. `handoff --task TASK_ID` prints the private task record; redact before sharing or committing.

On another worktree use the approved [handoff format](../templates/handoff.md) and inspect the exact branch/commit. Don't copy a cache to make it appear fresh. The index is disposable; use the toolchain to rebuild, not to remove the whole state directory. A stale or corrupt index does not prevent using the curated domain map and `git grep`. A task record is not disposable cache. No previous chat is required.
