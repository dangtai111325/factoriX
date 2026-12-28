// Report API contracts.
export type UUID = string;
export type UTC = string; // ISO 8601 with offset, normalized to UTC
export type Cursor = string;
export type Page<T> = { items: T[]; next_cursor: Cursor | null };
export type Revision = number;
export type ReportCapability = 'reports.read' | 'reports.manage' | 'reports.generate' | 'reports.schedule' | 'reports.download' | 'reports.shifts';
export type HistoryEvidence = 'batch_id' | 'reset_marker';
export type ReportInfo = {
  history_evidence?: HistoryEvidence[];
  role: 'EDGE' | 'CENTER';
  capabilities: ReportCapability[];
  limits: { max_blocks: number; max_sources: number; max_window_days: number; max_preview_rows: number };
  templates: TemplateKind[];
};
export type TemplateKind = 'blank' | 'production' | 'energy' | 'equipment_downtime' | 'alarm_event' | 'data_quality_connectivity' | 'integration';
export type Scope = {
  origin_ids: UUID[]; factory_ids: UUID[]; area_ids: UUID[]; line_ids: UUID[]; equipment_ids: UUID[]; model_ids: UUID[];
};
export type TimeRange = { from: UTC; to: UTC; timezone: string };
export type SourceKind = 'signal' | 'model_field' | 'alarm_journal' | 'operational_metric';
export type HistoryMode = 'operational' | 'recorded' | 'snapshot';
export type ReportSource = {
  id: UUID; kind: SourceKind; origin_id: UUID; label: string; path: string;
  data_type: string; unit: string | null; schema_revision: number | null;
  history_modes: HistoryMode[]; expected_interval_ms: number | null;
  available_from: UTC | null; available_to: UTC | null; latest_only: boolean;
};
export type SourceBinding = {
  source_id: UUID; kind: SourceKind; origin_id: UUID; schema_revision: number | null;
  mode: HistoryMode | null; unit: string | null;
  quality_policy: 'valid_only' | 'include_uncertain';
  method: 'min' | 'max' | 'sample_mean' | 'time_mean' | 'integral' | 'counter_delta' | 'batch_sum' | 'state_duration' | 'alarm_summary' | 'metric_summary' | 'quality_summary';
  interpolation: 'none' | 'step' | 'linear';
  max_gap_ms: number | null;
  reset_policy: 'none' | 'declared_reset' | 'declared_rollover';
  rollover_value: number | null;
};
type BlockBase = { id: UUID; title: string };
export type ReportBlock =
  | (BlockBase & { kind: 'header'; company: string; logo_id: UUID | null })
  | (BlockBase & { kind: 'text'; text: string })
  | (BlockBase & { kind: 'kpi'; bindings: SourceBinding[]; calculation: 'value' | 'ratio'; decimals: number })
  | (BlockBase & { kind: 'trend'; bindings: SourceBinding[]; decimals: number })
  | (BlockBase & { kind: 'bar'; bindings: SourceBinding[]; decimals: number })
  | (BlockBase & { kind: 'table'; bindings: SourceBinding[]; decimals: number; sort: 'time_asc' | 'time_desc' })
  | (BlockBase & { kind: 'alarm_table'; severity: string[]; bindings: SourceBinding[] })
  | (BlockBase & { kind: 'footer'; show_revision: boolean; show_page: boolean });
export type TemplateDraft = {
  name: string; description: string; template_kind: TemplateKind; scope: Scope;
  timezone: string; shift_id: UUID | null; destination_ids: UUID[]; blocks: ReportBlock[];
};
export type ReportTemplate = TemplateDraft & {
  id: UUID; owner_id: UUID; revision: Revision; updated_at: UTC; can_edit: boolean; can_generate: boolean;
};
export type BlockIssue = { block_id: UUID; source_id: UUID | null; code: string; message: string;
  source_label?: string; gap_from?: UTC; gap_to?: UTC };
export type Coverage = {
  required_sources: number; valid_sources: number; expected_samples: number | null; valid_samples: number;
  time_fraction: number | null; longest_gap_ms: number | null;
};
export type SourceEvidence = SourceBinding & {
  label: string; epoch: number | null; result_unit: string | null;
  extrema: { min: number | string | null; max: number | string | null } | null;
  coverage: Coverage; issues: string[];
};
export type PreviewBlock = { sources?: SourceEvidence[]; block_id: UUID; coverage: Coverage; issues: BlockIssue[]; rows: Record<string, unknown>[] };
export type ReportPreview = { sample: true; range: TimeRange; blocks: PreviewBlock[]; issues: BlockIssue[] };
export type RunState = 'QUEUED' | 'GENERATING' | 'COMPLETED' | 'PARTIAL' | 'FAILED' | 'CANCELLED';
export type Artifact = { format: 'pdf' | 'csv'; bytes: number; sha256: string; available: boolean };
export type ReportRun = {
  id: UUID; template_id: UUID; template_name: string; template_revision: Revision; version: number;
  state: RunState; range: TimeRange; scope: Scope; created_at: UTC; finished_at: UTC | null;
  progress: number | null; coverage: Coverage | null; issues: BlockIssue[]; artifacts: Artifact[];
  can_cancel: boolean; can_regenerate: boolean; can_download: boolean; previous_run_id: UUID | null;
};
export type GenerateInput = { template_id: UUID; expected_revision: Revision; range: TimeRange; scope: Scope | null };
export type ShiftPeriod = { name: string; start_local: string; end_local: string };
export type ShiftDraft = { name: string; factory_id: UUID | null; timezone: string; periods: ShiftPeriod[] };
export type Shift = ShiftDraft & { id: UUID; revision: Revision; can_edit: boolean };
export type ShiftPreview = { windows: { name: string; production_date: string; range: TimeRange }[]; issues: string[] };
export type ScheduleFrequency = 'manual' | 'daily' | 'weekly' | 'monthly' | 'shift';
export type ScheduleDraft = {
  name: string; template_id: UUID; frequency: ScheduleFrequency; timezone: string;
  local_time: string; weekdays: number[]; month_day: number | null; shift_id: UUID | null;
  grace_minutes: number; missed_policy: 'skip' | 'catch_up_one'; enabled: boolean;
};
export type ReportSchedule = ScheduleDraft & {
  id: UUID; revision: Revision; next_run_at: UTC | null; last_success_at: UTC | null; can_edit: boolean;
};
export type SchedulePreview = { next: { scheduled_at: UTC; range: TimeRange }[]; issues: string[] };
