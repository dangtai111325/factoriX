# Work state

Record progress in the external task state when it helps resume work: `harness task start`, `checkpoint`, and wiki/knowledge/graph `review`. These work on the existing VPS `main` as well as task branches; use `python3 -B -m harness` to invoke Harness. Keep only reviewed, redacted evidence in a handoff. The structured `delivery` ledger is optional and does not perform or authorize deployment, testing, remote integration or administrative closure. [Cleanup review](cleanup-review.md) is a historical candidate list, not authorization.

Use `task resume` to check `reconcile_required`, review the new revision and its evidence before continuing. Optional `task disposition` records a technical/business statement, not authenticated acceptance. A concise [handoff](../templates/handoff.md) suffices without the ledger.
