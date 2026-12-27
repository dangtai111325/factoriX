# Documentation ownership and drift

[Wiki](../../wiki/README.md) owns user instructions. [Technical documentation](../../docs/README.md) owns engineer-facing contracts and ADR history. Harness holds discovery, narrower implementation evidence and rules; use links, not parallel copies. [Discrepancies](../knowledge/discrepancies.md) records known gaps. Preserve public anchors and wiki image paths. Describe historically captured runtime behavior as historical, not as a new test result.

On each diff inventory the behaviors changed or removed, check frontend/backend/test consumers, update canonical docs and point the corresponding catalog entries to them. Record `wiki`, `knowledge`, `graph` explicitly with `updated`, `no_impact` plus reason, or `blocked`. Run `docs-check`, refresh graph and run `graph-check`. Neither validator proves prose correctness; the diff audit must check claims against real source, current revision, and relevant test coverage.

Use the [canonical ADR lifecycle](../../docs/README.md#quy-tắc-vòng-đời-quyết-định-và-baseline-adr-lifecycle) for material decisions and its six baseline dimensions: architecture/contract, design, source, build, deployment and data/config. Historical review snapshots are not current source or deployment evidence. Do not create parallel ADRs or registers.

Use [the delivery checklist](industrial-delivery.md) to reconcile the behavior of the current source and each deployed target. Include changes to business rules, lifecycle, failure semantics, storage, migration or rollback compatibility and UI workflow. Record customer-specific measurements in the private handoff for that run. Public examples must remain reproducible with synthetic inputs.
