/**
 * Dashboard Studio contract types (document schema v1, registry, runtime data).
 * Source of truth: the Dashboard Studio contract (docs/README.md, Part III). Keys mirror the backend JSON (snake_case).
 */

// ---------------------------------------------------------------------------------------------
// Document
// ---------------------------------------------------------------------------------------------

export type Breakpoint = 'lg' | 'md' | 'sm';
export const BREAKPOINT_COLUMNS: Record<Breakpoint, number> = { lg: 12, md: 6, sm: 1 };

export type RelativeRange = '5m' | '15m' | '30m' | '1h' | '3h' | '6h' | '12h' | '24h' | '2d' | '7d' | '30d';
export type TimeRange =
  | { kind: 'relative'; last: RelativeRange }
  | { kind: 'absolute'; start: string; end: string };

export type ThemePresetId = 'factorix_light' | 'control_room_dark' | 'industrial_neutral';

export interface ThemeSettings {
  preset: ThemePresetId;
  accent: string | null;
  canvas: string | null;
  surface: string | null;
  text: string | null;
  radius: number;
  gap: number;
  font_scale: number;
}

export type RefreshPolicy = 'live' | '10s' | '30s' | '1m' | '5m' | 'off';

export interface CanvasSettings {
  width: number;
  height: number;
  scale_mode: 'fit' | 'actual' | 'fill';
  background: string | null;
  grid_size: number;
  snap: boolean;
}

export interface DashboardSettings {
  theme: ThemeSettings;
  time_range: TimeRange;
  refresh: RefreshPolicy;
  row_height: number;
  layout_mode?: 'grid' | 'canvas';
  canvas?: CanvasSettings | null;
}

export interface DashboardVariable {
  id: string;
  label: string;
  type: 'resource';
  resource_type: string | null;
  default: string | null;
}

export type SourceRef =
  | { kind: 'signal'; signal_id: string }
  | { kind: 'model_field'; model_id: string; field_path: string; point_id?: string; field_id?: string }
  | { kind: 'signal_key'; variable: string; key: string }
  | { kind: 'role'; role: string };

/** Local panel coordinates from the top left, never latitude/longitude. */
export interface MarkerPosition { x: number; y: number; space: 'normalized' | 'pixels' }

export interface Binding {
  id: string;
  position?: MarkerPosition;
  role?: string;
  source: SourceRef;
  label: string | null;
  color: string | null;
  unit: string | null;
  scale: number;
  offset: number;
}

export interface GridRect { x: number; y: number; w: number; h: number }

export interface PropertyRuleWhen {
  op: 'eq' | 'ne' | 'lt' | 'lte' | 'gt' | 'gte' | 'between' | 'in';
  value?: unknown;
  from?: number;
  to?: number;
  inclusive?: boolean;
  values?: unknown[];
}

export interface PropertyRule {
  when: PropertyRuleWhen;
  then: unknown;
}

export interface PropertyLinearScale {
  input_min: number;
  input_max: number;
  output_min: number;
  output_max: number;
  clamp: boolean;
}

export interface PropertyBinding {
  id: string;
  target: string;
  binding_id: string | null;
  mode: 'direct' | 'rules' | 'linear_scale' | 'format';
  enabled: boolean;
  bad_quality: 'unknown' | 'last_known_marked';
  default?: unknown;
  rules?: PropertyRule[];
  linear_scale?: PropertyLinearScale;
  format?: string;
}

export interface PropertySpec {
  target: string;
  label: string;
  value_type: 'color' | 'number' | 'boolean' | 'text' | 'enum';
  allowed_modes: Array<'direct' | 'rules' | 'linear_scale' | 'format'>;
  default: unknown;
  min?: number;
  max?: number;
  max_length?: number;
  choices?: string[];
}

export interface CanvasGeometry {
  x: number;
  y: number;
  w: number;
  h: number;
  rotation: number;
  z_index: number;
}

export type CanvasObjectKind = 'widget' | 'symbol' | 'shape' | 'connector' | 'group' | 'label' | 'image';
export type CanvasShapeKind = 'rect' | 'rounded_rect' | 'ellipse' | 'diamond' | 'line' | 'arrow';
export type CanvasActionPage = 'overview' | 'factory_structure' | 'factory_graph' | 'connections' | 'signals' | 'models' | 'storage' | 'historian';

export interface CanvasObjectAction {
  kind: 'none' | 'inspect' | 'trend' | 'dashboard' | 'page' | 'live_data';
  dashboard_id: string | null;
  page: CanvasActionPage | null;
  carry_variables: boolean;
}

export interface CanvasObjectStyle {
  fill: string | null;
  stroke: string | null;
  stroke_width: number;
  dash: string;
  opacity: number;
  text_color: string | null;
  font_size: number;
  variant: string;
  fill_direction: 'bottom_up' | 'left_right';
  min: number;
  max: number;
  show_label: boolean;
  show_value: boolean;
  image_data: string | null;
}

export interface CanvasEndpoint {
  object_id?: string | null;
  port_id?: string | null;
  x?: number;
  y?: number;
}

export interface CanvasObject {
  id: string;
  kind: CanvasObjectKind;
  label: string;
  geometry: CanvasGeometry;
  locked: boolean;
  hidden: boolean;
  parent_id: string | null;
  symbol_ref?: { id: string; version: number } | null;
  shape_kind?: CanvasShapeKind | null;
  widget_id?: string | null;
  text: string;
  style: CanvasObjectStyle;
  bindings: Binding[];
  property_bindings: PropertyBinding[];
  from?: CanvasEndpoint | null;
  to?: CanvasEndpoint | null;
  route: 'straight' | 'orthogonal';
  points: number[][];
  action: CanvasObjectAction;
  /** Image objects only: reference to a dashboard-scoped custom symbol definition. */
  custom_symbol_id?: string | null;
  /** Symbol/image only: binding ids whose values are shown under the object (max 3). */
  display_binding_ids?: string[];
  /** New connectors only: `rotated` anchors native manifest ports on the rotated box. */
  anchor_geometry?: 'rotated' | null;
}

export interface CustomSymbolDef {
  id: string;
  name: string;
  width: number;
  height: number;
  /** `data:image/png;base64,…`; the server accepts PNG only for this field. */
  image_data: string;
}

export interface SymbolPrimitive {
  kind: 'rect' | 'circle' | 'ellipse' | 'line' | 'polyline' | 'polygon' | 'path' | 'fill_clip';
  role?: string;
  stroke_width?: number;
  dash?: string;
  x?: number;
  y?: number;
  w?: number;
  h?: number;
  rx?: number;
  ry?: number;
  cx?: number;
  cy?: number;
  r?: number;
  x1?: number;
  y1?: number;
  x2?: number;
  y2?: number;
  points?: number[][];
  d?: string;
  direction?: 'bottom_up' | 'left_right';
}

export interface SymbolPort {
  id: string;
  x: number;
  y: number;
}

export interface SymbolRole {
  id: string;
  label: string;
  kind: ValueKind;
  required: boolean;
}

export interface SymbolManifest {
  id: string;
  version: number;
  category: string;
  display_name: string;
  tags: string[];
  view_box: [number, number, number, number];
  default_size: { w: number; h: number };
  port_space?: 'view_box_v1' | 'normalized';
  source?: string;
  ports: SymbolPort[];
  roles: SymbolRole[];
  properties: string[];
  variants: string[];
  license: string;
  primitives: SymbolPrimitive[];
}

export interface SymbolCatalogResponse {
  schema_version: number;
  categories: Array<{ id: string; label: string }>;
  symbol_types: SymbolManifest[];
}

export interface DashboardWidget {
  id: string;
  type: string;
  version: number;
  title: string;
  layout: { lg: GridRect; md: GridRect | null; sm: GridRect | null };
  hidden: Record<Breakpoint, boolean>;
  time: { mode: 'dashboard' } | { mode: 'custom'; range: TimeRange };
  bindings: Binding[];
  property_bindings?: PropertyBinding[];
  options: Record<string, unknown>;
}

export interface DashboardDocument {
  schema_version: 1 | 2;
  settings: DashboardSettings;
  variables: DashboardVariable[];
  widgets: DashboardWidget[];
  objects?: CanvasObject[];
  /** Canvas-only palette of imported PNG symbols; omitted when empty. */
  custom_symbols?: CustomSymbolDef[];
}

// ---------------------------------------------------------------------------------------------
// API entities
// ---------------------------------------------------------------------------------------------

export interface DashboardSummary {
  id: string;
  name: string;
  description: string;
  status: 'DRAFT' | 'PUBLISHED';
  draft_revision: number;
  published_revision: number | null;
  published_at: string | null;
  has_unpublished_changes: boolean;
  widget_count: number;
  theme_preset: ThemePresetId | string;
  version: number;
  updated_at: string;
  archived_at: string | null;
}

export interface DashboardDetail extends Omit<DashboardSummary, 'status' | 'widget_count' | 'theme_preset'> {
  document: DashboardDocument;
  status?: 'DRAFT' | 'PUBLISHED';
  site_id?: string | null;
  created_at?: string;
  /** Notes of a legacy draft upgraded on read. */
  upgrade_notes?: string[];
}

export interface PublishedDashboard {
  id: string;
  name: string;
  description: string;
  revision: number;
  published_at: string;
  archived_at?: string | null;
  document: DashboardDocument;
}

export interface RevisionSummary {
  revision: number;
  published_at: string;
  published_by: string | null;
  published_by_name?: string | null;
  note: string;
  widget_count: number;
}

export interface ValidationIssue {
  severity: 'error' | 'warning';
  code: string;
  message: string;
  widget_id?: string;
  binding_id?: string;
  path?: string;
}

export interface TemplateRole { id: string; label: string; value_kinds: ValueKind[]; required: boolean; description?: string }
export interface DashboardTemplate {
  id: string;
  label: string;
  description: string;
  category: string;
  builtin: boolean;
  roles: TemplateRole[];
  widget_count: number;
  /** `grid` (dashboard widgets) or `canvas` (Process Canvas objects). */
  layout_mode?: 'grid' | 'canvas';
  /** Widgets of a grid template, canvas objects of a canvas template. */
  object_count?: number;
  /** The dashboard this template was saved from (tenant templates). */
  dashboard_id?: string | null;
  variables: DashboardVariable[];
}

export interface ThemePreset {
  id: ThemePresetId;
  label: string;
  description: string;
  tokens: ThemeTokens;
}

// ---------------------------------------------------------------------------------------------
// Registry
// ---------------------------------------------------------------------------------------------

export type ValueKind = 'number' | 'boolean' | 'string' | 'any';
export type OptionGroup = 'general' | 'data' | 'display' | 'thresholds' | 'style';
export type OptionType =
  | 'boolean' | 'integer' | 'number' | 'string' | 'text' | 'color' | 'enum'
  | 'enum_list' | 'ranges' | 'string_list' | 'number_list' | 'columns' | 'regions'
  | 'thresholds' | 'mappings' | 'image' | 'dashboard_ref' | 'page_ref' | 'resource_ref' | 'variable_ref';

export interface OptionSpec {
  key: string;
  label: string;
  group: OptionGroup;
  type: OptionType;
  default: unknown;
  min?: number;
  max?: number;
  choices?: Array<{ value: string; label: string }>;
  max_length?: number;
  nullable?: boolean;
  help?: string;
  show_if?: { key: string; in: unknown[] };
}

export interface WidgetRole { id: string; label: string; required: boolean; max?: number }

export interface WidgetTypeDef {
  type: string;
  version: number;
  label: string;
  category: 'value' | 'status' | 'trend' | 'compare' | 'distribution' | 'table' | 'industrial' | 'content';
  description: string;
  icon: string;
  default_size: { w: number; h: number };
  min_size: { w: number; h: number };
  data: {
    min_bindings: number;
    max_bindings: number;
    value_kinds: ValueKind[];
    history: 'none' | 'optional' | 'required';
    roles: WidgetRole[] | null;
  };
  options: OptionSpec[];
  property_targets?: string[];
  release_tier?: string;
  capability_gate?: string;
}

export interface RegistryLimits {
  max_widgets: number;
  max_series_per_query: number;
  default_points: number;
  max_points: number;
  max_range_days: number;
  max_resolve_refs: number;
  max_document_bytes: number;
  /** Server names (dash-be): the client normalises them onto the fields above. */
  default_max_points?: number;
  max_window_days?: number;
  max_variables?: number;
  max_bindings_per_document?: number;
  max_widget_height?: number;
  max_y?: number;
  max_canvas_objects?: number;
  max_v2_document_bytes?: number;
  max_custom_symbols?: number;
}

export interface WidgetRegistry {
  schema_version: number;
  supported_schema_versions?: number[];
  widget_types: WidgetTypeDef[];
  property_specs?: PropertySpec[];
  limits: RegistryLimits;
  enums?: Record<string, string[]>;
}

export interface Threshold { value: number; color: string; label?: string }
export type Mapping =
  | { kind: 'value'; value: string; label: string; color: string }
  | { kind: 'range'; from: number | null; to: number | null; label: string; color: string };

// ---------------------------------------------------------------------------------------------
// Sources and resolution
// ---------------------------------------------------------------------------------------------

export interface SourceProvenance {
  owner_kind?: string;
  origin_installation_id?: string | null;
  origin_label?: string | null;
  fleet_installation_id?: string | null;
  link_status?: string | null;
  effective_mode?: string | null;
  fidelity?: string | null;
  read_only?: boolean;
  sync_mode?: string | null;
  note?: string | null;
  [key: string]: unknown;
}

export interface SourceCapabilities {
  latest: boolean;
  live: boolean;
  historical: boolean;
  history_modes: Array<'operational' | 'recorded'>;
  fidelity: 'operational_full' | 'managed_recorded' | 'model_snapshots' | 'postgres_fallback' | 'unavailable' | 'latest_only';
  notes: string[];
}

export interface SourceErrorDiagnostics {
  code: string;
  message: string;
  source_kind?: string | null;
  source_id?: string | null;
  origin_kind?: string | null;
  origin_installation_id?: string | null;
  origin_label?: string | null;
  link_status?: string | null;
  effective_mode?: string | null;
  lifecycle_status?: string | null;
  resource_id?: string | null;
  variable?: string | null;
  key?: string | null;
  provenance?: SourceProvenance | null;
}

export interface ResolvedSource {
  source: SourceRef;
  ok: boolean;
  token?: string;
  kind?: 'signal' | 'model_field';
  label?: string;
  resource?: {
    id: string | null;
    name: string;
    code?: string;
    type_key?: string;
    parent_id?: string | null;
    path?: string[];
    read_only?: boolean;
    origin_label?: string | null;
    origin_installation_id?: string | null;
    link_status?: string | null;
  } | null;
  value_type?: string | null;
  /** number | boolean | string | json | unknown (server verdict). */
  value_kind?: string | null;
  unit?: string | null;
  signal_id?: string;
  key?: string;
  model_id?: string;
  field_path?: string;
  is_timestamp?: boolean;
  capabilities?: SourceCapabilities;
  provenance?: SourceProvenance | null;
  read_only?: boolean;
  error?: SourceErrorDiagnostics;
}

// ---------------------------------------------------------------------------------------------
// Runtime data handed to renderers
// ---------------------------------------------------------------------------------------------

/** Server verdict of a value; `unknown` when the server did not say (never assumed GOOD). */
export type DataState = 'good' | 'uncertain' | 'bad' | 'stale' | 'delayed' | 'no_data' | 'unknown';

export interface LatestValue {
  value: unknown;               // after scale/offset for numbers
  raw: unknown;                 // as received
  ts: number | null;            // acquisition/sample time (ms epoch)
  quality: string | null;       // GOOD | UNCERTAIN | BAD | null
  freshness: string | null;     // FRESH | DELAYED | STALE | NO_DATA | null
  effective_status: string | null;
  reason_code: string | null;
  state: DataState;
  unit?: string | null;
  provenance?: SourceProvenance | null;
  readOnly?: boolean;
}

/** The plotted ordinate is a mean; reductions use the actual contributing samples. */
export interface HistoryBucket {
  first: number | null;
  last: number | null;
  firstTs: number | null;
  lastTs: number | null;
  lastQuality?: string | null;
  min: number | null;
  max: number | null;
  count: number | null;
}
export type EndpointPolicy = 'numeric_contributors' | 'non_null' | 'selected_rows';
export interface HistoryPoint {
  t: number;
  v: unknown;
  q: string | null;
  bucket?: HistoryBucket;
  endpointPolicy?: EndpointPolicy;
}

export interface QualityWindow { start: number; end: number; quality: string }

export interface HistoryData {
  endpointPolicy?: EndpointPolicy;
  /** Historian half-open quality intervals in epoch milliseconds. */
  qualitySegments?: QualityWindow[];
  status: string;               // OK | NO_DATA | PARTIAL | ERROR … as returned by the Historian
  points: HistoryPoint[];       // ascending time, scale/offset applied to numbers
  downsampled: boolean;
  truncated: boolean;
  fidelity: string;
  notes: string[];
  bucket_ms: number | null;
  next_cursor: string | null;
  provenance?: SourceProvenance | null;
  readOnly?: boolean;
  coverage?: Record<string, unknown> | null;
}

export interface SeriesData {
  binding: Binding;
  role: string | null;
  resolved: ResolvedSource | null;
  error: SourceErrorDiagnostics | null;
  label: string;
  unit: string | null;
  color: string;
  value_kind: 'number' | 'boolean' | 'string' | 'json' | 'unknown';
  latest: LatestValue | null;
  history: HistoryData | null;
  /** Optional runtime comparison. Never part of the saved dashboard document. */
  previous?: HistoryData | null;
  provenance?: SourceProvenance | null;
  readOnly?: boolean;
}

export interface WidgetData {
  status: 'loading' | 'ready' | 'error' | 'unbound';
  error: string | null;
  series: SeriesData[];
  warnings: string[];
  notes?: string[];
  /** Resolved resource for widgets bound to a resource (equipment). */
  resource: { id: string; name: string; code?: string; path: string[] } | null;
}

export interface ThemeTokens {
  canvas: string;
  surface: string;
  surface_alt: string;
  text: string;
  text_muted: string;
  border: string;
  accent: string;
  good: string;
  warning: string;
  bad: string;
  stale: string;
  palette: string[];
  chart_grid: string;
  chart_axis: string;
  radius: number;
  gap: number;
  font_scale: number;
  dark: boolean;
}

export type NavTarget =
  | { kind: 'dashboard'; dashboard_id: string; carry_variables: boolean }
  | { kind: 'page'; page: string }
  | { kind: 'signal'; signal_id: string }
  | { kind: 'resource'; resource_id: string };

export interface WidgetRendererProps {
  widget: DashboardWidget;
  def: WidgetTypeDef;
  /** options merged with registry defaults */
  options: Record<string, unknown>;
  data: WidgetData;
  theme: ThemeTokens;
  size: { width: number; height: number };
  mode: 'view' | 'edit';
  timeRange: { start: number; end: number };
  onNavigate: (target: NavTarget) => void;
  onPopupTrend?: (series: SeriesData[], title?: string) => void;
}

// ---------------------------------------------------------------------------------------------
// Frontend core additions (API envelopes, source catalog). Added by the Studio/runtime layer;
// every type above is unchanged.
// ---------------------------------------------------------------------------------------------

export interface DashboardListResponse { items: DashboardSummary[] }

export interface DashboardImportResult extends DashboardDetail {
  warnings?: Array<string | { code?: string; message: string; widget_id?: string; binding_id?: string }>;
}

export interface DashboardExport {
  format: 'factorix.dashboard';
  format_version: number;
  exported_at: string;
  name: string;
  description: string;
  document: DashboardDocument;
}

export interface ValidationResult { ok: boolean; issues: ValidationIssue[] }

export interface RevisionDetail {
  revision: number;
  published_at: string;
  note: string;
  document: DashboardDocument;
}

/** One Asset Model resource of `GET /dashboards/sources` (`resources[]`). */
export interface SourceResource {
  id: string;
  name: string;
  code: string;
  type_key: string;
  path: string[] | string | null;
  parent_id: string | null;
  read_only?: boolean;
  origin_installation_id?: string | null;
  origin_label?: string | null;
  link_status?: string | null;
}

/** One selectable source of the catalog (signal or Data Model field), normalised by the client. */
export interface SourceItem {
  kind: 'signal' | 'model_field';
  token: string;
  key: string;
  label: string;
  value_type: string | null;
  unit: string | null;
  quality: string | null;
  freshness: string | null;
  last_value: unknown;
  has_last_value: boolean;
  last_at: string | null;
  resource_id: string | null;
  signal_id?: string;
  model_id?: string;
  model_name?: string;
  field_path?: string;
  /** The SourceRef to store verbatim in a binding (from the server). */
  source: SourceRef | null;
  /** number | boolean | string | json | unknown (server verdict). */
  value_kind: string | null;
  capabilities: SourceCapabilities | null;
  provenance?: SourceProvenance | null;
  read_only?: boolean;
  origin_label?: string | null;
  origin_installation_id?: string | null;
  link_status?: string | null;
}

/**
 * One independent Data Model of the `models[]` array (`GET /dashboards/sources`, `GET /storage/sources?view=models`).
 * A model is listed once, whatever resource it is (or is not) attached to; only its fields are selectable.
 */
export interface ModelCatalogField {
  /** Backend series token: `mod:<model id>:<field path>`. */
  id: string;
  label: string;
  field_path: string;
  value_type: string | null;
  /** `mapping` = computed from a mapped signal, `calculated` = computed by the model itself. */
  field_mode: 'mapping' | 'calculated' | null;
  unit: string | null;
  last_value: unknown;
  quality: string | null;
  state: string | null;
  provenance?: SourceProvenance | null;
  read_only?: boolean;
  origin_label?: string | null;
  link_status?: string | null;
}

export interface ModelCatalogEntry {
  id: string;
  display_name: string;
  description?: string | null;
  state?: string | null;
  sample_ms?: number | null;
  fields: ModelCatalogField[];
  provenance?: SourceProvenance | null;
  read_only?: boolean;
  origin_label?: string | null;
  link_status?: string | null;
}

export interface SourceCatalog {
  items: SourceItem[];
  resources: SourceResource[];
  /** Every Data Model exactly once, independent of any resource. Empty on an older server. */
  models: ModelCatalogEntry[];
}

export interface ResolveResponse { items: ResolvedSource[] }

/** `GET /api/v1/data-models/{id}/latest`. `body` is the exact JSON text of the last sample. */
export interface ModelLatest {
  body: string | null;
  sampled_at: string | null;
  errors: Array<{ path?: string; code?: string; message?: string }>;
  fields?: Array<{ path: string; quality: string; reason?: string | null }>;
}

/** `POST /api/v1/historian/query` request (only the keys the dashboard runtime sends). */
export interface HistorianQueryRequest {
  sources: string[];
  start: string;
  end: string;
  mode: 'operational' | 'recorded';
  resolution: 'auto' | 'raw';
  max_points: number;
}

export interface HistorianPointRaw {
  ts: string;
  value: unknown;
  quality: string | null;
  record_kind: string;
  first?: unknown;
  last?: unknown;
  first_ts?: string | null;
  last_ts?: string | null;
  last_quality?: string | null;
  min?: number | string | null;
  max?: number | string | null;
  count?: number | null;
  data_epoch?: number | null;
}

export interface HistorianSeriesRaw {
  stats?: { endpoint_policy?: EndpointPolicy };
  quality_segments?: Array<{ start: string; end: string; quality: string }>;
  integer_precision_limited?: boolean;
  series_key: string;
  status: string;
  fidelity: string;
  points: HistorianPointRaw[];
  downsampled: boolean;
  truncated: boolean;
  bucket_ms?: number | null;
  next_cursor?: string | null;
  coverage_notes?: string[];
  unit?: string | null;
  value_type?: string | null;
  display_name?: string;
  provenance?: SourceProvenance | null;
  read_only?: boolean;
  coverage?: Record<string, unknown> | null;
}

export interface HistorianQueryResponseRaw {
  series_list: HistorianSeriesRaw[];
  downsampled?: boolean;
  history_available?: boolean;
  coverage_notes?: string[];
  next_cursor?: string | null;
  start?: string;
  end?: string;
}

/** `GET /api/v1/dashboards/remote` item: a mirrored Edge dashboard, always read-only. */
export interface RemoteDashboardItem {
  id: string;
  remote: true;
  read_only: true;
  metadata_only: boolean;
  capability: 'read_only_viewer' | 'metadata_only';
  capability_reason: string | null;
  capability_message: string | null;
  name: string;
  description: string;
  status: 'PUBLISHED';
  published_revision: number;
  revision: number;
  published_at: string | null;
  updated_at: string | null;
  widget_count: number | null;
  origin_id: string | null;
  origin_installation_id: string | null;
  origin_label: string | null;
  edge_label: string | null;
  fleet_installation_id: string | null;
  link_status: string | null;
  last_seen_at: string | null;
  permissions: Record<string, unknown>;
  provenance: SourceProvenance | null;
}

export interface RemoteDashboardDetail extends RemoteDashboardItem {
  document: DashboardDocument | null;
  issues?: ValidationIssue[];
  upgrade_notes?: string[];
}

export interface RemoteDashboardListResponse {
  items: RemoteDashboardItem[];
  total?: number;
  observed_at?: string;
}
