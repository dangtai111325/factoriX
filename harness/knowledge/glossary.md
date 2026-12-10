# Glossary

- **Installation role:** product capabilities attached to EDGE or CENTER; distinct from user authorization and from the physical Ubuntu VPS.
- **Control plane / time-series data plane:** operational metadata and configuration versus historical measurements. Read the [contracts](technical-reference.md) for per-table ownership.
- **Freshness vs quality:** freshness considers recency/scheduling; quality describes an observation. Effective status combines applicable rules, not merely the last numeric value.
- **Flow evidence:** source entrypoint annotated with symbol and behavior. Catalog evidence is not proof of a runtime event.
- **Worktree:** branch checkout sharing a Git object store, not a sandbox. The harness index and checkpoints are separate from product state.
- **Verification gap:** expected property for which the exact test or trustworthy observation is missing. Record the gap rather than claiming PASS.
