# Dashboard Studio: document schema, widget registry, publish and source resolution

The dashboard document: widgets, bindings to signals or model fields, layout, theming, validation, revisions and publication.

The registry has 50 widgets. Alarm summary uses the scoped incident counts shared with the console bell and needs no data binding. Check the published field identity and current source permission together when opening a published dashboard.

## What it owns

- The document model, source kinds and the depth limits on grouping.
- Validation of references, bindings, fit and history requirements.
- Publish, revise, restore, duplicate, archive and export operations, plus the published read path.

## Entry points

- [apps/center/src/factorix/application/dashboards/documents.py](../../../apps/center/src/factorix/application/dashboards/documents.py)
- [apps/center/src/factorix/application/dashboards/registry.py](../../../apps/center/src/factorix/application/dashboards/registry.py)
- [apps/center/src/factorix/application/dashboards/service.py](../../../apps/center/src/factorix/application/dashboards/service.py)
- [apps/center/src/factorix/application/dashboards/sources.py](../../../apps/center/src/factorix/application/dashboards/sources.py)
- [apps/center/src/factorix/application/dashboards/validation.py](../../../apps/center/src/factorix/application/dashboards/validation.py)
- [apps/center/src/factorix/transport/http/routers/dashboards.py](../../../apps/center/src/factorix/transport/http/routers/dashboards.py)

## Where the data lives

- Drafts and published revisions are separate rows; the revision list is append-only.
- Templates and themes are stored per tenant and can be patched independently of a dashboard.

## How to verify

- [apps/center/tests/unit/test_dashboard_documents.py](../../../apps/center/tests/unit/test_dashboard_documents.py)
- [apps/center/tests/unit/test_dashboard_registry.py](../../../apps/center/tests/unit/test_dashboard_registry.py)
- [apps/center/tests/unit/test_dashboard_service.py](../../../apps/center/tests/unit/test_dashboard_service.py)
- [apps/center/tests/unit/test_dashboard_sources.py](../../../apps/center/tests/unit/test_dashboard_sources.py)
- [apps/center/tests/unit/test_dashboard_api.py](../../../apps/center/tests/unit/test_dashboard_api.py)
- [apps/center/tests/unit/test_dashboard_canvas_and_symbols.py](../../../apps/center/tests/unit/test_dashboard_canvas_and_symbols.py)
- [apps/center/tests/unit/test_dashboard_properties.py](../../../apps/center/tests/unit/test_dashboard_properties.py)
- [apps/center/tests/unit/test_dashboard_product_catalog.py](../../../apps/center/tests/unit/test_dashboard_product_catalog.py)
- [apps/center/tests/integration/dashboards/test_dashboards_api.py](../../../apps/center/tests/integration/dashboards/test_dashboards_api.py)
- [apps/web/tests/dashboardExtra.test.ts](../../../apps/web/tests/dashboardExtra.test.ts)

## Related flows

- `dashboard-realtime` — Dashboard realtime: published document, resolved sources, pushed values

## Invariants that hold here

- `publish-blocked-on-invalid` — An invalid dashboard cannot be published

## Gotchas

- The editor edits a draft; the view page reads the published revision. They are not the same document.
- Publication is blocked while validation reports errors, and no revision number is consumed by a failed publish.
- A widget that needs history is validated differently from a live-only widget.
- Portable dashboard export is an opt-in client envelope `factorix.dashboard.roles` v1. Direct signal and model references become roles. Resource defaults reset. Existing role and variable references are counted, not resolved. The import preview compares only authorized catalog entries within the selected origin by exact asset code, source key, field, type and unit, then repeats discovery before submission. Unresolved and many-to-one proposals remain roles. The existing import endpoint validates a standard draft, with full checks required at publish. Test `portableDashboard.test.ts` and `sourceSearch.test.ts` alongside the saved document tests.
- The 96 native symbols in 11 categories use declarative geometry. Keep stable native IDs, port names and coordinates for existing diagrams. Equipment families span processes and sites. Empty canvases can insert unbound process sketches as one undoable edit. Missing native ports warn on a draft and block publication. Never ingest arbitrary SVG into the renderer or replace dashboard images on load.
- Check the built-in drawing against the intended service and existing port orientation. ISO 10628-2 Table 2 items 15.2, 22.4, 24.1 and 24.15 inform the centrifugal pump, swing check, viewing glass and horizontal steam trap. The differential pressure pair follows the instrument and impulse-line conventions in ISA-5.1. Preserve native port coordinates and fill geometry across library revisions. Visual references do not imply print conformance or DEXPI interchange.
- [Starter drawings](../../../apps/web/src/features/dashboard/canvas/starterDrawings.ts) set `style.dash` to an empty string and `style.stroke_width` to 1 for two pressure taps and 4 for eight process lines. These canvas units apply only on insertion. Existing labels and styles persist. [SymbolRenderer](../../../apps/web/src/features/dashboard/canvas/SymbolRenderer.tsx) shows the first nonempty value among the dynamic title, stored label and current library name. Manual connections default to `Connection` and width 3. Annotation lines and arrows remain shapes. The inspector exposes color and routing but no width picker. [CoordinateCanvas](../../../apps/web/src/features/dashboard/canvas/CoordinateCanvas.tsx) adds one unit for selection and applies flow dashes at render time. Check `processStarters.test.ts` and [operator guidance](../../../docs/dashboard-operator.md#read-a-process-drawing).
- Symbol ports marked `view_box_v1` are in viewBox units. Both the editor and connector resolver use `normalizedPort`. Unversioned normalized client ports, explicit coordinates and bbox anchors retain their own conventions. Regression tests cover rotation, resizing, bilingual lookup and scoped browser preferences in `apps/web/tests/symbolLibrary.test.ts`.
- Canvas v2 documents may carry `custom_symbols` (dashboard-scoped PNG definitions, ≤ 24, ≤ 512 px, PNG data URL only),
  `custom_symbol_id` on `kind: "image"`, `display_binding_ids` (symbol or custom image; ≤ 3; absent = legacy default
  readout, `[]` = none) and connector `anchor_geometry` with reserved `bbox_00`…`bbox_15` endpoints (four corners plus
  the quarter, middle and three-quarter points of each side). SVG exists only in the browser import path and is
  rasterized before saving.
- `live_data` is a click action reserved for symbols and custom image symbols; readouts and its dialog show the latest
  subscribed value, not history. A dangling bbox anchor keeps the draft warning and blocks publish via completeness.
- An older strict backend may reject a document that uses these fields at write/validation time, so a partial
  backend/frontend rollback after such a document is saved is not supported.

## Remote published dashboard reads

Remote routes require dashboard read permission and resolve tenant-owned, accessible published mirrors from confirmed Edge enrollments. The viewer maps fixed references to active identities of that Edge, never guesses a local replacement, and falls back to metadata for unsupported documents or dynamic/unmapped sources. A manual draft rebind does not change a published revision.

## Live multi-origin sources

The latest table can show Edge health for its bound origins. Per-origin counts describe all accessible active signals there. The dashboard freshness banner counts its own bindings. Never use link status as a freshness verdict. Re-resolve sources after catalog changes and reconnect, and avoid claiming a cached ONLINE status when disconnected. Timeseries legend aliases retain origin and unit, with full paths for ambiguous captions. Check an open viewer through revocation and recovery using [distributed acceptance](../../runbooks/edge-center-acceptance.md).

## Single-panel editing and source selection

Local viewers with `dashboard.write` can open **Edit panel** from a grid or canvas widget menu. Kiosk mode and remote mirrors exclude the editor. [PanelEditor](../../../apps/web/src/pages/15_Dashboards/studio/PanelEditor.tsx) reads the current draft. Match exactly one widget by ID and type, refuse missing or replaced widgets, and preserve the raw draft outside the selected panel. PATCH with that draft's version. A conflict requires a fresh read, never an overwrite. Saving does not publish. Verify duplicate titles, discard, two concurrent editors, unchanged sibling widgets, and the published revision. Layout changes and publishing remain in Studio.

Batch source selection respects role, widget and document limits. Portable mappings use explicit prefixes, longest matching prefix once, scoped to one destination. Changing destination invalidates approval. Compare types and configured units. Never guess missing units. Count canvas objects and widgets separately. The import summary groups repeated unbound roles by looking up the owner and binding IDs. Keep per-location validation in Studio. In recorded mode ignore saved live-append flags, including during pending requests. Use two widgets to compare operational and recorded data in the same dashboard.

Use the [chart reference](../../../docs/dashboard-chart-reference.md) to review units, invalid inputs, bin boundaries, baseline limits, prior-period queries and raw sample requirements. Test source changes and stale requests independently from rendering.
