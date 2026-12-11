# Authoritative checkout on the VPS

From a trusted terminal: `ssh vps`. This SSH alias is client-specific; ask the maintainer to provision your own SSH account/key and verify the host key. Do not turn off verification or copy anyone else's identity. If access is blocked, report it; don't substitute a Windows checkout.

```sh
cd /srv/dangtai/iiot-platform/repo
git rev-parse --show-toplevel
git rev-parse HEAD
git --no-optional-locks status --short --branch
git worktree list
```

The main checkout and Docker deployment are distinct. Bootstrap preserved product baseline `5bb8200c4c43b70c5c82aeec143c315b6660441c`; verify SHA on each task. The Harness lives in the repository. Production Compose configuration lives separately in `/srv/dangtai/iiot-platform/deploy`. For a new approved feature plan the agent chooses a task ID and creates its named branch/worktree under `/srv/dangtai/iiot-platform/worktrees/` without asking the owner to do so (from the canonical checkout: `sh harness/ops/open-feature.sh TASK_ID`), then launches an `AGENTS.md`-aware coding client **with that worktree as its CWD**. Root instructions are auto-discovered only in a workspace containing them, not through a background SSH command to another machine. No package, index or source checkout goes on the user's PC.

Optional launcher: `sh harness/ops/session.sh` followed by your already installed AGENTS.md-aware client and its normal arguments. It verifies the worktree and runs the client from its root. It does not install an agent, change rules outside this checkout, or turn a Windows workspace into a remote one. After that one-time workspace selection, an ordinary request needs no mention of rules or Harness.

Read [START_HERE](../START_HERE.md) next. The VPS checkout and GitHub `main` may differ until a push has been verified. Keep the coding CWD in Git. Use an already authorized release channel for the separate operational step in [feature delivery](feature-delivery.md); plan approval does not provision access or override host/repository policy.
