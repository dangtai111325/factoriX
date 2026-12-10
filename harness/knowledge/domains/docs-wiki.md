# Product documentation and operator wiki

Narrative documentation: architecture notes, operator guides, contract descriptions and the UI wiki with screenshots.

## What it owns

- The root README describing architecture, contracts and runbooks.
- The docs tree for operator and API guides.
- The wiki tree with step-by-step UI walkthroughs and images.

## Entry points

- [README.md](../../../README.md)
- [docs/README.md](../../../docs/README.md)
- [apps/README.md](../../../apps/README.md)

## Where the data lives

- Markdown and images in the repository; nothing here executes.
- Where documentation and code disagree, the code is authoritative.

## How to verify

No automated test covers this domain; verification is manual.

## Related flows

None of the twelve catalogued flows runs through this domain directly.

## Gotchas

- Several documented limits are stale. For example the historian documentation implies a higher default point count than the code allows; check the constants before quoting a number.
- Wiki screenshots are not regenerated automatically and may show older navigation.
- Do not add integration claims here that are not backed by code paths in the catalog.
