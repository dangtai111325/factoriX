# Engineering knowledge

- [System map](architecture.md), [glossary](glossary.md), [technical reference](technical-reference.md), [known discrepancies](discrepancies.md).
- Use `python3 -B -m harness map` for domain IDs, exact entrypoints, tests and curated flows. The [domain catalog](../catalog/domains.json) owns machine-readable routing. The [flow catalog](../catalog/flows.json) connects cross-process entrypoints without pretending every edge is a function call.
- [Contract catalog](../catalog/contracts.json), [invariants](../catalog/invariants.json) and [feature status](../catalog/features.json) must be checked against the current source. Observation of a production action requires separate evidence; this harness does not collect production data.
- [Installer release workflow](../runbooks/installer-release.md) and [commercialization backlog](../../COMMERCIALIZATION_BACKLOG.md), including paused OTA, recovery and qualification limits.
