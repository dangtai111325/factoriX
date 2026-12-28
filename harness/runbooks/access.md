# Authoritative checkout on the VPS

Use `ssh vps` with your authorized account and normal host-key verification. Never substitute a Windows mirror or borrow another identity. The standard code and Harness checkout is `/srv/dangtai/iiot-platform/repo`.

```sh
cd /srv/dangtai/iiot-platform/repo
git rev-parse --show-toplevel
git status --short --branch
git rev-parse HEAD
git worktree list
```

The existing `iiot-platform` worktree is the default place to edit and commit locally. A clean tree is preferred; inspect existing edits and do not stage, undo or overwrite unrelated work. Do not fetch, force-sync or push merely because local `iiot-platform` differs from its remote. Use `open-feature.sh` only when a new task worktree was requested, or resume the requested existing worktree. Read [START_HERE](../START_HERE.md) from the chosen checkout.

A checkout is not the running Docker image. Resolve managed installations by their registry identity; see [local deployment](feature-delivery.md). An AGENTS-aware client must open the appropriate worktree or be directed to read its rules over SSH. `sh harness/ops/preflight.sh` and `sh harness/ops/session.sh` are optional helpers, not new approval gates.
