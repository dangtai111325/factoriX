# Shared operator source lookup, Data Inspector and dependency graph

UUID-keyset search and save-time re-resolution, committed model evidence and permission-filtered consumers. Structure pages twenty children per expansion. Data Flow and Dependencies traverse the selected point; legacy or unverifiable evidence stays explicitly unknown.

## Investigating a change

Resolve by serving UUID even when two Edges use identical source labels. Page through the chosen scope and verify it again at save. For a formula, use the committed evaluation and its recorded inputs.

Model search paginates server-side. Check the selected resource scope and origin before opening a field from another consumer. On Knowledge Graph, the visible count reflects the expanded tree. A historian bucket average summarizes evidence over its interval and does not represent an individual sample.

## Source

- [data_sources.py](../../../apps/center/src/factorix/application/data_sources.py)
- [graph.py](../../../apps/center/src/factorix/transport/http/routers/graph.py)
- [SharedSourcePicker.tsx](../../../apps/web/src/features/dataSources/SharedSourcePicker.tsx)
- [SourceInspector.tsx](../../../apps/web/src/features/dataSources/SourceInspector.tsx)
- [KnowledgeGraphPage.tsx](../../../apps/web/src/pages/04_KnowledgeGraph/KnowledgeGraphPage.tsx)

## Tests

- [test_source_evaluation_explanation.py](../../../apps/center/tests/unit/test_source_evaluation_explanation.py)
- [test_operator_source_inspector.py](../../../apps/center/tests/integration/test_operator_source_inspector.py)
- [test_data_api_model_identity.py](../../../apps/center/tests/integration/test_data_api_model_identity.py)
- [progressiveTree.test.ts](../../../apps/web/tests/progressiveTree.test.ts)
- [sourceSelection.test.ts](../../../apps/web/tests/sourceSelection.test.ts)

## Evidence boundary

Legacy or replica evaluations may lack per-input evidence. The 450-points-per-Edge fixture verifies identity and pagination. Deployment latency requires separate measurements.

[Edge–Center acceptance runbook](../../runbooks/edge-center-acceptance.md) · [Verification runbook](../../runbooks/verification.md)
