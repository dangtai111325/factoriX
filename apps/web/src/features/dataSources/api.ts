import { api } from '../../api/client';

export type Kind = 'signal' | 'model_field';
export interface Binding {
  point_id: string; origin_id: string; kind: Kind; revision: number; data_type: string; unit: string | null;
}
export interface Source extends Binding {
  protocol?:string|null; link_status?:string|null; preview?:{value:unknown;quality?:string;freshness?:string;source_time?:string;
    acquired_at?:string;reason?:string}|null;
  label: string; key: string; asset_path: string[]; origin_label: string; source_id: string; replica: boolean;
  model_id: string | null; field_path: string | null; field_id: string | null; resource_id: string | null;
  capabilities: { latest: boolean; historical: boolean; history_modes: string[]; fidelity: string; notes: string[] };
}
export interface CalculationObservation {
  point_id: string;
  label: string;
  origin_label: string;
  key: string;
  asset_path: string[];
  quality: string;
  availability: 'MISSING' | 'NULL' | 'PRESENT';
  sample_at: string | null;
  received_time_used: boolean;
  unit: string | null;
}
export interface Evidence {
  source: Source;
  latest: Record<string, unknown> | null;
  calculation: {mode?: string; expression?: string; strict_mode?: string; evidence: string;
    display_expression?: string; site_timezone?: string; observations?: CalculationObservation[];
    recent?: { evaluated_at: string; evaluation_id: string; schema_revision: number; zero: boolean;
      evidence: 'COALESCE_METADATA'; observations: CalculationObservation[];
      decisions: { calls: number; fallbacks: number; unresolved: number } }[];
    decisions?: { calls: number; fallbacks: number; unresolved: number };
    coverage?: string; substituted?:string|null; inputs?: {point_id:string;label:string;origin_label:string;role:string;value:unknown;unit:string|null;
      quality:string|null;source_time:string|null;reason:string|null;valid:boolean}[];
    evaluation_id?: string; evaluated_at?: string; schema_revision?: number} | null;
}
export function bindingOf({point_id,origin_id,kind,revision,data_type,unit}: Source): Binding {
  return {point_id,origin_id,kind,revision,data_type,unit};
}
export async function checkBindings(sources: Source[],signal?:AbortSignal) {
  const answer = await api<{items:{point_id:string;status:'CURRENT'|'CHANGED'|'UNAVAILABLE';source?:Source}[]}>(
    '/api/v1/data-sources/resolve', {method:'POST',signal,body:JSON.stringify({bindings:sources.map(bindingOf)})});
  if (answer.items.length !== sources.length || answer.items.some((r,i) => r.point_id !== sources[i].point_id || r.status !== 'CURRENT' || !r.source))
    throw new Error('One or more sources changed or are unavailable. Reload and review the selection.');
  return answer.items.map(i => i.source!);
}
export function sourcePath(s: Source) { return [s.origin_label,...s.asset_path,s.label].filter(Boolean).join(' › '); }
