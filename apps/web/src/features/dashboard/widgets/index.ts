/**
 * Widget renderer registry: one body renderer per registry type (docs/README.md, Part III §4).
 * Renderers draw only the widget BODY inside `size.width × size.height`; the chrome (title, background,
 * border, padding, loading/unbound/error states) belongs to the runtime.
 *
 * Chart widgets (ECharts) are code-split: each is a `React.lazy` module wrapped in its own Suspense
 * boundary with a skeleton, so pages that never show a chart do not download ECharts. Value, table and
 * content widgets are plain React/SVG and load eagerly.
 */
import { createElement, lazy, Suspense, type ComponentType } from 'react';
import type { WidgetRendererProps } from '../types';
import { ChartPlaceholder } from './shared';
import { loadLazyModule } from '../../../lib/lazyModuleLoad';
import { KpiWidget } from './KpiWidget';
import { GaugeWidget } from './GaugeWidget';
import { ProgressWidget } from './ProgressWidget';
import { StatusWidget } from './StatusWidget';
import { AlarmSummaryWidget } from './AlarmSummaryWidget';
import { LatestTableWidget } from './LatestTableWidget';
import { HistoryTableWidget } from './HistoryTableWidget';
import { EquipmentWidget } from './EquipmentWidget';
import { TextWidget } from './TextWidget';
import { ImageWidget } from './ImageWidget';
import { DividerWidget } from './DividerWidget';
import { LinkWidget } from './LinkWidget';
import {
  BulletWidget,
  CollectionWidget,
  DashboardListWidget,
  RangeIndicatorWidget,
  ValueGridWidget,
} from './ex/R1ValueAndListWidgets';
import {
  AssetComparisonWidget,
  SparklineMatrixWidget,
  StatusHistoryWidget,
  SummaryTableWidget,
} from './ex/R1TableAndCompareWidgets';

type Renderer = ComponentType<WidgetRendererProps>;

function lazyChart(name: string, load: () => Promise<Renderer>): Renderer {
  const Lazy = lazy(async () => ({ default: await loadLazyModule(load) }));
  const Chart = (props: WidgetRendererProps) => createElement(Suspense, { fallback: createElement(ChartPlaceholder, { theme: props.theme, size: props.size }) }, createElement(Lazy, props));
  Chart.displayName = name;
  return Chart;
}

export const WIDGET_RENDERERS: Record<string, ComponentType<WidgetRendererProps>> = {
  kpi: KpiWidget,
  gauge: GaugeWidget,
  progress: ProgressWidget,
  status: StatusWidget,
  alarm_summary: AlarmSummaryWidget,
  timeseries: lazyChart('TimeseriesWidget', () => import('./TimeseriesWidget').then((m) => m.TimeseriesWidget)),
  state_timeline: lazyChart('StateTimelineWidget', () => import('./StateTimelineWidget').then((m) => m.StateTimelineWidget)),
  bar: lazyChart('BarWidget', () => import('./BarWidget').then((m) => m.BarWidget)),
  pie: lazyChart('PieWidget', () => import('./PieWidget').then((m) => m.PieWidget)),
  histogram: lazyChart('HistogramWidget', () => import('./HistogramWidget').then((m) => m.HistogramWidget)),
  scatter: lazyChart('ScatterWidget', () => import('./ScatterWidget').then((m) => m.ScatterWidget)),
  latest_table: LatestTableWidget,
  history_table: HistoryTableWidget,
  equipment: EquipmentWidget,
  text: TextWidget,
  image: ImageWidget,
  divider: DividerWidget,
  link: LinkWidget,
  // R1 Universal Core (11)
  asset_comparison: AssetComparisonWidget,
  summary_table: SummaryTableWidget,
  sparkline_matrix: SparklineMatrixWidget,
  bullet: BulletWidget,
  range_indicator: RangeIndicatorWidget,
  value_grid: ValueGridWidget,
  status_history: StatusHistoryWidget,
  heatmap_matrix: lazyChart('HeatmapMatrixWidget', () => import('./ex/R1TableAndCompareWidgets').then((m) => m.HeatmapMatrixWidget)),
  pareto: lazyChart('ParetoWidget', () => import('./ex/R1TableAndCompareWidgets').then((m) => m.ParetoWidget)),
  dashboard_list: DashboardListWidget,
  collection: CollectionWidget,
  // R2 Advanced Generic (12)
  pivot_table: lazyChart('PivotTableWidget', () => import('./ex/R2AnalyticsWidgets').then((m) => m.PivotTableWidget)),
  heatmap_distribution: lazyChart('HeatmapDistributionWidget', () => import('./ex/R2AnalyticsWidgets').then((m) => m.HeatmapDistributionWidget)),
  calendar_heatmap: lazyChart('CalendarHeatmapWidget', () => import('./ex/R2AnalyticsWidgets').then((m) => m.CalendarHeatmapWidget)),
  boxplot: lazyChart('BoxplotWidget', () => import('./ex/R2AnalyticsWidgets').then((m) => m.BoxplotWidget)),
  waterfall: lazyChart('WaterfallWidget', () => import('./ex/R2AnalyticsWidgets').then((m) => m.WaterfallWidget)),
  ohlc: lazyChart('OhlcWidget', () => import('./ex/R2AnalyticsWidgets').then((m) => m.OhlcWidget)),
  radar: lazyChart('RadarWidget', () => import('./ex/R2MultiAndTopologyWidgets').then((m) => m.RadarWidget)),
  parallel: lazyChart('ParallelWidget', () => import('./ex/R2MultiAndTopologyWidgets').then((m) => m.ParallelWidget)),
  treemap: lazyChart('TreemapWidget', () => import('./ex/R2MultiAndTopologyWidgets').then((m) => m.TreemapWidget)),
  node_graph: lazyChart('NodeGraphWidget', () => import('./ex/R2MultiAndTopologyWidgets').then((m) => m.NodeGraphWidget)),
  spatial_heatmap: lazyChart('SpatialHeatmapWidget', () => import('./ex/R2MultiAndTopologyWidgets').then((m) => m.SpatialHeatmapWidget)),
  event_log: lazyChart('EventLogWidget', () => import('./ex/R2MultiAndTopologyWidgets').then((m) => m.EventLogWidget)),
  // R3 Specialized / Capability-Gated (9)
  sankey: lazyChart('SankeyWidget', () => import('./ex/R3SpecializedWidgets').then((m) => m.SankeyWidget)),
  wind_rose: lazyChart('WindRoseWidget', () => import('./ex/R3SpecializedWidgets').then((m) => m.WindRoseWidget)),
  geomap: lazyChart('GeomapWidget', () => import('./ex/R3SpecializedWidgets').then((m) => m.GeomapWidget)),
  gantt: lazyChart('GanttWidget', () => import('./ex/R3SpecializedWidgets').then((m) => m.GanttWidget)),
  deviation_chart: lazyChart('DeviationChartWidget', () => import('./ex/R3SpecializedWidgets').then((m) => m.DeviationChartWidget)),
  operating_envelope: lazyChart('OperatingEnvelopeWidget', () => import('./ex/R3SpecializedWidgets').then((m) => m.OperatingEnvelopeWidget)),
  spc: lazyChart('SpcWidget', () => import('./ex/R3SpecializedWidgets').then((m) => m.SpcWidget)),
  frequency_spectrum: lazyChart('FrequencySpectrumWidget', () => import('./ex/R3SpecializedWidgets').then((m) => m.FrequencySpectrumWidget)),
  capability_distribution: lazyChart('CapabilityDistributionWidget', () => import('./ex/R3SpecializedWidgets').then((m) => m.CapabilityDistributionWidget)),
};
