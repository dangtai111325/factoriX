/**
 * Historian catalog reads: the physical storage tree of the Center and the independent Data Models.
 *
 *   GET /api/v1/historian/sources/database?include_system=false
 *       → { databases:[{ database, display_name, stables:[{ stable, display_name, is_system,
 *             subtables:[{ subtable, display_name, recording_status,
 *               columns:[{ column, token, value_type, unit, source_label, binding_status }] }] }] }] }
 *       `token` is the series token of the column: `subtable:<database>.<subtable>:<column>`.
 *
 *   GET /api/v1/storage/sources?view=models
 *       → the historic keys plus `models:[{ id, display_name, description, state, sample_ms,
 *             fields:[{ id:"mod:<model id>:<path>", label, field_path, value_type,
 *                       field_mode:"mapping"|"calculated", unit, last_value, quality, state }] }]`
 *       Each Data Model appears exactly once, independent of any resource.
 *
 * Nothing is cached here: the picker fetches on mount and again when `useCatalogSync` fires.
 */
import { api } from '../../api/client';
import type { ModelCatalogEntry, ModelCatalogField } from '../../features/dashboard/types';

// ------------------------------------------------------------------ physical storage tree

export interface HistorianSourceColumn {
  column: string;
  token: string;
  value_type: string | null;
  unit: string | null;
  source_label: string | null;
  binding_status: string | null;
  source_origin?: string | null;
  read_only?: boolean;
  origin_label?: string | null;
  origin_installation_id?: string | null;
}

export interface HistorianSourceSubtable {
  subtable: string;
  display_name: string;
  recording_status: string | null;
  columns: HistorianSourceColumn[];
}

export interface HistorianSourceStable {
  stable: string;
  display_name: string;
  is_system: boolean;
  subtables: HistorianSourceSubtable[];
}

export interface HistorianSourceDatabase {
  database: string;
  display_name: string;
  stables: HistorianSourceStable[];
}

type Raw = Record<string, unknown>;
const str = (v: unknown): string => (v === null || v === undefined ? '' : String(v));
const strOrNull = (v: unknown): string | null => (v === null || v === undefined || v === '' ? null : String(v));
const arr = (v: unknown): Raw[] => (Array.isArray(v) ? (v.filter((x) => x && typeof x === 'object') as Raw[]) : []);

export async function getHistorianDatabaseSources(opts: { includeSystem?: boolean } = {}, signal?: AbortSignal): Promise<HistorianSourceDatabase[]> {
  const qs = opts.includeSystem ? '' : '?include_system=false';
  const res = await api<Raw>(`/api/v1/historian/sources/database${qs}`, { signal });
  return arr(res?.databases)
    .map((d) => {
      const database = str(d.database);
      return {
        database,
        display_name: str(d.display_name || database),
        stables: arr(d.stables)
          .map((s) => {
            const stable = str(s.stable);
            return {
              stable,
              display_name: str(s.display_name || stable),
              is_system: s.is_system === true,
              subtables: arr(s.subtables)
                .map((t) => {
                  const subtable = str(t.subtable);
                  return {
                    subtable,
                    display_name: str(t.display_name || subtable),
                    recording_status: strOrNull(t.recording_status),
                    columns: arr(t.columns)
                      .map((c) => {
                        const column = str(c.column);
                        return {
                          column,
                          // The server sends the token; the documented format is the fallback.
                          token: str(c.token) || `subtable:${database}.${subtable}:${column}`,
                          value_type: strOrNull(c.value_type),
                          unit: strOrNull(c.unit),
                          source_label: strOrNull(c.source_label),
                          binding_status: strOrNull(c.binding_status),
                          source_origin: strOrNull(c.source_origin),
                          read_only: c.read_only === true || Boolean(c.provenance),
                          origin_label: strOrNull(c.origin_label),
                          origin_installation_id: strOrNull(c.origin_installation_id),
                        };
                      })
                      .filter((c) => c.column && c.token),
                  };
                })
                .filter((t) => t.subtable),
            };
          })
          .filter((s) => s.stable),
      };
    })
    .filter((d) => d.database);
}

// ------------------------------------------------------------------ Data Models (one entry per model)

function modelField(raw: Raw, modelId: string): ModelCatalogField {
  const fieldPath = str(raw.field_path);
  const prov = raw.provenance && typeof raw.provenance === 'object' ? (raw.provenance as Record<string, unknown>) : null;
  return {
    id: str(raw.id) || (fieldPath ? `mod:${modelId}:${fieldPath}` : ''),
    label: str(raw.label || fieldPath || raw.id),
    field_path: fieldPath,
    value_type: strOrNull(raw.value_type),
    field_mode: raw.field_mode === 'calculated' ? 'calculated' : raw.field_mode === 'mapping' ? 'mapping' : null,
    unit: strOrNull(raw.unit),
    last_value: raw.last_value === undefined ? null : raw.last_value,
    quality: strOrNull(raw.quality),
    state: strOrNull(raw.state),
    provenance: prov ? ({ ...prov, read_only: true } as unknown as ModelCatalogField['provenance']) : null,
    read_only: raw.read_only === true || Boolean(prov),
    origin_label: strOrNull(raw.origin_label ?? prov?.origin_label),
    link_status: strOrNull(raw.link_status ?? prov?.link_status),
  };
}

export async function getModelSources(signal?: AbortSignal): Promise<ModelCatalogEntry[]> {
  const res = await api<Raw>('/api/v1/storage/sources?view=models', { signal });
  return arr(res?.models)
    .map((m) => {
      const id = str(m.id);
      return {
        id,
        display_name: str(m.display_name || m.name || id),
        description: strOrNull(m.description),
        state: strOrNull(m.state),
        sample_ms: typeof m.sample_ms === 'number' ? m.sample_ms : null,
        fields: arr(m.fields)
          .map((f) => modelField(f, id))
          .filter((f) => f.id),
      };
    })
    .filter((m) => m.id);
}
