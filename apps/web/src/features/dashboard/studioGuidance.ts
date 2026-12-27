import type { Binding, WidgetData, WidgetRole, WidgetTypeDef } from './types';
import { normalizeSearch } from './sourceSearch';

export const starters = [
  { type: 'kpi', task: 'Read a value', example: 'One sensor, such as line pressure' },
  { type: 'timeseries', task: 'Plot a trend', example: 'Temperature over time · needs history' },
  { type: 'state_timeline', task: 'Check run and stop times', example: 'Equipment states · needs history' },
];

const examples: Record<string, string> = {
  kpi: 'Live reading · pressure, speed or temperature',
  timeseries: 'Compare temperature trends over a shift',
  status: 'Equipment running, idle or stopped',
  state_timeline: 'When the machine stopped and for how long',
  latest_table: 'Inspect quality and freshness across a line',
  scatter: 'Compare pressure against flow at matching times',
  operating_envelope: 'Compare paired X/Y readings with an allowed region',
  frequency_spectrum: 'Inspect vibration peaks from a waveform',
  calendar_heatmap: 'Compare a meter by hour or day',
  pareto: 'Rank the largest contributors to a total',
  gauge: 'Compare level with configured limits',
  alarm_summary: 'Check active alarms before handover',
};

const aliases: Record<string, string> = {
  kpi: 'giá trị hiện tại áp suất nhiệt độ tốc độ',
  timeseries: 'trend line history đồ thị xu hướng nhiệt độ biểu đồ đường',
  gauge: 'dial speedometer đồng hồ áp suất',
  status: 'on off trạng thái chạy dừng',
  state_timeline: 'downtime uptime thời gian chạy dừng',
  alarm_summary: 'cảnh báo sự cố',
  latest_table: 'live table bảng giá trị tức thời',
  history_table: 'bảng lịch sử',
  scatter: 'xy correlation tương quan',
  operating_envelope: 'xy giới hạn vùng vận hành',
  frequency_spectrum: 'fft vibration phổ tần số rung',
  calendar_heatmap: 'heat map lịch giờ ngày',
  geomap: 'map tọa độ sơ đồ vị trí',
  spatial_heatmap: 'sensor tọa độ mặt bằng',
  node_graph: 'resource tài sản sơ đồ',
  sankey: 'flow dòng chảy',
  pivot_table: 'bảng tổng hợp',
  spc: 'quality control chart kiểm soát chất lượng',
};

export function widgetMatches(def: WidgetTypeDef, query: string, categoryName: string) {
  const text = normalizeSearch([
    def.label, def.description, def.type.replace(/_/g, ' '), def.type, categoryName, aliases[def.type],
    examples[def.type], ...(def.data.roles || []).map(r => r.label),
  ].filter(Boolean).join(' '));
  return normalizeSearch(query).trim().split(/\s+/).every(word => text.includes(word));
}

export function sourceRequirement(def: WidgetTypeDef) {
  const { min_bindings: min, max_bindings: max, value_kinds: kinds, history } = def.data;
  if (!max) return '';
  const quantity = min === max ? String(min) : min + '–' + max;
  const kind = kinds.length !== 1 || kinds[0] === 'any' ? '' :
    kinds[0] === 'number' ? ' numeric' : kinds[0] === 'string' ? ' text' : ' boolean';
  return quantity + kind + (max === 1 ? ' source' : ' sources') + (history === 'required' ? ' · history required' : '');
}

export function bindingHint(def: WidgetTypeDef) {
  const roles = def.data.roles?.filter(r => r.required).map(r => r.label);
  return [roles?.length ? 'Choose ' + roles.join(' and ') : sourceRequirement(def), examples[def.type]].filter(Boolean).join('. ');
}

export function roleRemaining(role: WidgetRole, bindings: Binding[]) {
  return Math.max(0, (role.max ?? 1) - bindings.filter(b => b.role === role.id).length);
}

export function nextRole(roles: WidgetRole[] | null, bindings: Binding[]) {
  const free = roles?.filter(r => roleRemaining(r, bindings) > 0) || [];
  return (free.find(r => r.required && !bindings.some(b => b.role === r.id)) || free[0])?.id;
}

export function missingReadings(def: WidgetTypeDef, data: WidgetData, lost: boolean) {
  if (!data.series.length || data.status === 'error' || data.status === 'unbound') return null;
  const history = def.data.history === 'required';
  const readings = data.series.some(s => (s.history?.points.length || 0) > 0 ||
    (!history && s.latest?.value != null));
  if (readings) return null;
  if (lost) return { title: 'Waiting for connection', text: 'Reconnect, then choose Refresh now to check for data.' };
  if (data.status !== 'ready' || !history) return null;
  if (data.series.some(s => s.history?.status === 'ERROR' || s.history?.status === 'UNAVAILABLE')) {
    return { title: 'History unavailable', text: 'Check recording or replication for this source. Open panel notes for details.' };
  }
  if (data.series.every(s => ['NO_DATA', 'OK'].includes(s.history?.status || ''))) {
    return { title: 'No history in this window', text: 'Try a longer time range or check when recording started.' };
  }
  return null;
}
