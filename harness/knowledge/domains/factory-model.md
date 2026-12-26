# ISA-95 resource tree, relations and knowledge graph

The physical and logical hierarchy: enterprise, site, area, equipment and the resources beneath them, plus the graph view over those relations.

## What it owns

- Hierarchy nodes and the flexible parent rules.
- Resource codes and the neighbour queries used by the graph view.
- The projection of hierarchy paths into UNS topic strings.

## Entry points

- [apps/center/src/factorix/domain/resources.py](../../../apps/center/src/factorix/domain/resources.py)
- [apps/center/src/factorix/modules/resources.py](../../../apps/center/src/factorix/modules/resources.py)
- [apps/center/src/factorix/transport/http/routers/sites_resources.py](../../../apps/center/src/factorix/transport/http/routers/sites_resources.py)
- [apps/center/src/factorix/transport/http/routers/graph.py](../../../apps/center/src/factorix/transport/http/routers/graph.py)

## Where the data lives

- Hierarchy is tenant-scoped PostgreSQL rows with explicit parent references.
- Topic strings are derived at read time from the current hierarchy.

## How to verify

- [apps/center/tests/unit/test_hierarchy_flexible.py](../../../apps/center/tests/unit/test_hierarchy_flexible.py)
- [apps/center/tests/unit/test_resource_codes.py](../../../apps/center/tests/unit/test_resource_codes.py)
- [apps/center/tests/unit/test_graph_neighbors.py](../../../apps/center/tests/unit/test_graph_neighbors.py)
- [apps/center/tests/unit/test_commercial_generalization.py](../../../apps/center/tests/unit/test_commercial_generalization.py)

## Related flows

None of the twelve catalogued flows runs through this domain directly.

## Invariants that hold here

- `uns-identity-uuid` — Topic names are projections, identity is the signal UUID

## Gotchas

- Renaming a node changes topic projections but not stored series, because series are keyed by signal UUID.
- Depth is data, not schema; do not hardcode a fixed number of levels.
- Moving a resource is a relation change, and it can affect which Edge owns a connection.

## Resource hierarchy edits

Insert and promote are transactional primary-containment edits with version and dependency checks. Promote archives the selected node and preserves identities of the promoted direct children and their descendants. References are secondary edges; clone creates independent IDs and excludes input bindings and history. Typed attribute inheritance follows primary containment only. These implementation contracts require offline tests; live mutation acceptance needs authorization for test objects.

The local Edge administrator can preview the scoped factory restructuring inventory, including Cell child promotions and retained-dependency blockers. Preview is read-only. Newly introduced permanent deletion of resource, signal and model definitions is disabled by default; the server rejects these mutations unless the explicit permanent-delete setting is enabled after verification. Archive remains separate. The structural Site/Plant apply operation is not released.

## Center tree boundaries

The common parent and mount placement belong to Center. A mounted branch represents an origin-specific subtree, with its own origin badge and color. Use installation and source IDs for identity. Matching labels never authorize a cross-origin merge. Local insert, promote, move and archive operations belong to the owning installation. Verify the applied revision, active counts and surviving identities after compound changes. See [distributed acceptance](../../runbooks/edge-center-acceptance.md).

### Knowledge Graph search

Enter and Shift+Enter follow the matched resource ID, including its origin on Center.
[Search framing](../../../apps/web/src/pages/04_KnowledgeGraph/graphMatchView.ts)
includes the signal group only when both nodes fit at a readable scale. Check the
[viewport cases](../../../apps/web/tests/graphMatchView.test.ts) and the actual
resource position on wide multi-origin layouts. A correct counter alone is insufficient.


## Bounded graph and source inspection

The authenticated console uses one operator catalog for signal and model-field lookup. Start at [the Graph router](../../../apps/center/src/factorix/transport/http/routers/graph.py) and [the source read model](../../../apps/center/src/factorix/application/data_sources.py). The list uses UUID keyset pagination. Multi-selection pages keep the current filter and de-duplicate by serving ID. Bulk selection cancels on filter changes and preserves the prior selection if it exceeds the binding limit. Only visible signal rows subscribe to live updates. Resolve compares the serving ID, owner installation, source kind, type, unit and revision. Inspection intersects mirror rows with current replica permissions. An integration application's Explorer uses its own signed-key projection; the operator catalog can reveal more than an external application grant permits.

Model explanation uses the committed evaluation ID, schema revision and epoch. For strict summaries, input values, status and coverage come from that same persisted body; inspect individual input rows only after validating their present origin and visibility. Legacy evaluations can have output evidence alone. The Inspector never substitutes current readings for missing historical inputs. A replica without current revision-bound evaluation evidence reports an unknown value. An offline origin is identified in diagnostics. The model-field catalog transmits immutable identity metadata for fields already visible under pairing policy. External publication still requires a separate recipient-specific declaration.

[Asset view](../../../apps/web/src/pages/04_KnowledgeGraph/assetView.ts) includes every authorized asset unless a focus or origin filter is active. Per-asset controls create signal groups on demand. View in graph resolves the exact signal against the authorized catalog, expands its owner and prioritizes the selected row. Test repeated names across origins and signals on non-leaf assets. Live quality changes must not trigger layout.

- [PostgreSQL tests](../../../apps/center/tests/integration/test_operator_source_inspector.py) exercise accent-insensitive lookup, real HTTP resolution and revocation.
- [Model identity tests](../../../apps/center/tests/integration/test_data_api_model_identity.py) distinguish ordinary metadata from onward grants.
- [Strict evaluation tests](../../../apps/center/tests/unit/test_source_evaluation_explanation.py) exercise missing inputs and mismatched owners.
- [Asset view tests](../../../apps/web/tests/assetView.test.ts) check wide hierarchies, focus and signal ownership.

[Asset layout](../../../apps/web/src/pages/04_KnowledgeGraph/assetLayout.ts) arranges the hierarchy in separate subtree bands. A dragged position survives signal expansion until reset. Cross-links never define a parent. Test the [layout invariants](../../../apps/web/tests/assetLayout.test.ts) and [viewport](../../../apps/web/tests/graphMatchView.test.ts) separately from storage diagrams.
