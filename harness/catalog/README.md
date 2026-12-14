# Catalog source and evidence

JSON inputs are human-maintained, not copied from an AI trace. Relative paths point to Git files; steps in a flow express a source-verified path or explicitly named candidate branch. The positional index stores the input file digest and line. Navigational guesses are not callers or runtime evidence.

- `domains.json`: ownership patterns, entrypoints, candidate tests and summary.
- `features.json`: observed feature scope and lifecycle (`implemented`, `partial`, `planned`, `legacy`).
- `contracts.json`: cross-component agreement, implementation and test paths, explicit gaps.
- `invariants.json`: rules associated with affected domains and existing tests or a named gap.
- `flows.json`: ordered entrypoints and failure behavior, with exact source/test references.
- `doc-claims.jsonl`: checked documentation anchors and source observations; this is review evidence, not a promise of complete runtime knowledge.

`planned_paths` (domains, contracts, invariants) and `planned_steps` (flows) are promotion queues, not graph links: they name files that exist in the working tree but are not tracked by Git yet, which is why the indexer cannot resolve them. Promote a planned path into `paths`, `entrypoints` or `steps` in the same commit that tracks the file; a planned path that is already tracked is a defect, and a tracked path that is missing from the index fails the gate.

Keep `domains` and `paths` current on rename or deletion. Run `context`, `index`, `graph-check`, `docs-check` after catalog changes. The release gate reports missing paths or coverage rather than inventing links. See [documentation rules](../rules/documentation.md).
