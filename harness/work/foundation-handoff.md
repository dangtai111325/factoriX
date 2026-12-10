# Foundation handoff

Development branch: `harness/foundation`. Start from the [project instructions](../../AGENTS.md) in the approved VPS worktree. Use `git rev-parse HEAD` for the delivered commit and do not confuse it with the running product baseline `5bb8200c4c43b70c5c82aeec143c315b6660441c`.

This delivery adds repository guidance, evidence catalogs, an offline source index and a revision-bound development workflow without changing any application module, product test, Dockerfile, workflow or deployed container. The existing [wiki](../../wiki/README.md) and [technical reference](../../docs/README.md) are canonical at the same paths. Review the [documentation claims](../catalog/README.md), [unknowns](../knowledge/discrepancies.md) and [cleanup candidates](cleanup-review.md) rather than interpreting old test results as new evidence.

Reproduce the development checks from the worktree. They never authorize a product operation:

```sh
python3 -B -m harness index --full
python3 -B -m harness graph-check
python3 -B -m harness.bench.smoke
python3 -B -m harness verify --profile harness-only --baseline 5bb8200c4c43b70c5c82aeec143c315b6660441c
```

No product suites or production browser requests are part of this delivery. Graph traversal does not prove runtime calls, and the 12 prompts are an acceptance suite, not a promise about every query. The handoff drill used a separate source-review session; the launcher confirms CWD, not IDE-specific discovery behavior. The maintainer decides when to push or merge. There is no production release step for this change.
