# Authoritative checkout on the VPS

From a trusted terminal: `ssh vps`. This SSH alias is client-specific; ask the maintainer to provision your own SSH account/key and verify the host key. Do not turn off verification or copy anyone else's identity. If access is blocked, report it; don't substitute a Windows checkout.

```sh
cd /srv/dangtai/source/iiot-platform
git rev-parse --show-toplevel
git rev-parse HEAD
git --no-optional-locks status --short --branch
git worktree list
```

The main checkout and Docker deployment are distinct. Bootstrap preserved product baseline `5bb8200c4c43b70c5c82aeec143c315b6660441c`; verify SHA on each task. The harness delivery was built in `harness/foundation`, at `/srv/dangtai/worktrees/iiot-platform/harness-foundation`. Before a new task, have the maintainer identify the appropriate approved branch, create a separate named worktree there, and launch an `AGENTS.md`-aware coding client **with that worktree as its CWD**. Root instructions are auto-discovered only in a workspace containing them, not through a background SSH command to another machine. No package, index or source checkout goes on the user's PC.

Optional launcher: `sh harness/ops/session.sh` followed by your already installed AGENTS.md-aware client and its normal arguments. It verifies the worktree and runs the client from its root. It does not install an agent, change rules outside this checkout, or turn a Windows workspace into a remote one. After that one-time workspace selection, an ordinary request needs no mention of rules or Harness.

Read [START_HERE](../START_HERE.md) next. If this branch has not been merged, the baseline `main` will not contain these instructions. Use the delivered worktree until the maintainer approves that merge. Never point a coding session at the production Compose directory.
