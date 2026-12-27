// Pure helpers for the strict multi-Edge summary creation controls in the Data Model wizard.
// The strict config stores stable installation/signal UUIDs and exact units; output fields follow
// the keys produced by the strict model evaluator (per-factory fields use the user-supplied keys).
import type { EdgeMirrorTabsResponse, FleetEdgeItem } from '../../../features/edge/types';
import { resourcePaths } from '../../../features/edge/sourceLabels';
import { signalRef } from '../rules';
import type { CatalogIndex } from '../rules';
import { newField, newRule } from '../spec';
import type { BodyNode, ContainerNode, FieldNode, StrictFactorySpec, StrictSpec, ValueType } from '../types';
import { isContainer, STRICT_MAX_ORIGINS, STRICT_MIN_ORIGINS } from '../types';

export const STRICT_FACTORY_KEY_RE = /^[A-Za-z0-9_.-]{1,64}$/;
const STRICT_UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Aggregate and metadata keys produced by evaluate_strict_model, in body order. */
export const STRICT_FIXED_OUTPUT_KEYS = [
  'total_production_rate',
  'total_power',
  'specific_energy_rate',
  'status',
  'reason',
  'evaluated_at',
  'publish_timestamp',
  'source_timestamp',
  'coverage',
  'inputs',
] as const;

export type StrictSignalRole = 'production' | 'power';
export type StrictUnitField = 'productionUnit' | 'powerUnit' | 'specificEnergyUnit';

export interface StrictFactoryDraft {
  /** User-supplied factory key; prefixes the per-factory output fields. */
  key: string;
  /** Confirmed Edge origin installation UUID (canonical lowercase). */
  originId: string;
  /** Stable center UUID of an active mirrored production-rate signal. */
  productionRateSignalId: string;
  /** Stable center UUID of an active mirrored power signal. */
  powerSignalId: string;
}

export interface StrictDraft {
  enabled: boolean;
  productionUnit: string;
  powerUnit: string;
  specificEnergyUnit: string;
  factories: StrictFactoryDraft[];
}

export interface StrictOriginOption {
  /** Fleet installation row id used to load the mirrors endpoint. */
  edgeId: string;
  /** Stable origin installation UUID stored in the strict config. */
  originInstallationId: string;
  label: string;
  linkStatus: string;
}

export interface StrictMirrorSignal {
  /** Stable signal UUID (replica_signals.center_id) stored in the strict config. */
  id: string;
  key: string;
  name: string;
  unit: string | null;
  status: string;
  resourceId: string;
  resourcePath?: string;
}

export interface StrictMirrorSnapshot {
  originInstallationId: string;
  label: string;
  linkStatus: string;
  signals: StrictMirrorSignal[];
}

export interface StrictDraftIssue {
  code: string;
  message: string;
  factoryIndex?: number;
  role?: 'key' | 'origin' | StrictSignalRole | 'unit' | 'global';
}

export interface StrictValidationContext {
  originOptions: StrictOriginOption[];
  originsLoading: boolean;
  originsError: string | null;
  mirrors: Readonly<Record<string, StrictMirrorSnapshot>>;
  mirrorLoading: Readonly<Record<string, boolean>>;
  mirrorErrors: Readonly<Record<string, string>>;
}

export interface StrictDraftValidation {
  enabled: boolean;
  valid: boolean;
  pending: boolean;
  issues: StrictDraftIssue[];
  /** Format-valid strict spec derived from the draft (can exist while pending/context issues remain). */
  spec?: StrictSpec;
  outputKeys: string[];
}

export interface StrictOutputFieldSpec {
  key: string;
  mode: 'mapping' | 'calculated';
  valueType: ValueType;
  signalId?: string;
  exprText?: string;
}

export const normalizeStrictId = (value: unknown): string => (typeof value === 'string' ? value.trim().toLowerCase() : '');

export const isStrictUuid = (value: unknown): boolean => typeof value === 'string' && STRICT_UUID_RE.test(value.trim());

function emptyFactoryDraft(): StrictFactoryDraft {
  return { key: '', originId: '', productionRateSignalId: '', powerSignalId: '' };
}

/** Initial draft from a saved strict config, or a disabled draft for legacy/create models. */
export function draftFromStrict(strict?: StrictSpec): StrictDraft {
  if (!strict) {
    return {
      enabled: false,
      productionUnit: '',
      powerUnit: '',
      specificEnergyUnit: '',
      factories: Array.from({ length: STRICT_MIN_ORIGINS }, emptyFactoryDraft),
    };
  }
  const factories = strict.factories.map((f) => {
    if (!f) return emptyFactoryDraft();
    return {
      key: f.key,
      originId: normalizeStrictId(f.origin_installation_id),
      productionRateSignalId: normalizeStrictId(f.production_rate_signal_id),
      powerSignalId: normalizeStrictId(f.power_signal_id),
    };
  });
  return {
    enabled: true,
    productionUnit: strict.production_unit,
    powerUnit: strict.power_unit,
    specificEnergyUnit: strict.specific_energy_unit,
    factories,
  };
}

/** Confirmed Edge origins from the fleet list, deduplicated by stable origin installation UUID. */
export function confirmedOriginOptions(edges: FleetEdgeItem[]): StrictOriginOption[] {
  const byOrigin = new Map<string, StrictOriginOption>();
  for (const edge of edges || []) {
    if (String(edge?.enrollment_state || '').trim().toUpperCase() !== 'CONFIRMED') continue;
    const originInstallationId = normalizeStrictId(edge.origin_installation_id);
    if (!edge?.id || !isStrictUuid(originInstallationId)) continue;
    const option: StrictOriginOption = {
      edgeId: String(edge.id),
      originInstallationId,
      label: String(edge.label || ''),
      linkStatus: String(edge.link_status || ''),
    };
    const current = byOrigin.get(originInstallationId);
    if (!current || (current.linkStatus !== 'ONLINE' && option.linkStatus === 'ONLINE')) {
      byOrigin.set(originInstallationId, option);
    }
  }
  return Array.from(byOrigin.values()).sort(
    (a, b) => a.label.localeCompare(b.label, undefined, { numeric: true }) || a.originInstallationId.localeCompare(b.originInstallationId),
  );
}

export function normalizeMirrorResponse(raw: EdgeMirrorTabsResponse): StrictMirrorSnapshot {
  const paths = resourcePaths((raw?.resources || []).map((r) => ({
    ...r, id: r.center_id, parent_id: r.mapped_parent_id,
  })));
  return {
    originInstallationId: normalizeStrictId(raw?.origin_installation_id),
    label: String(raw?.label || ''),
    linkStatus: String(raw?.link_status || ''),
    signals: (Array.isArray(raw?.signals) ? raw.signals : []).map((s) => ({
      id: normalizeStrictId(s.center_id),
      key: String(s.key || ''),
      name: String(s.display_name || s.key || ''),
      unit: typeof s.unit === 'string' ? s.unit : null,
      status: String(s.status || ''),
      resourceId: String(s.mapped_resource_id || ''),
      resourcePath: paths.get(s.mapped_resource_id),
    })),
  };
}

export function strictSignalLabel(signal: StrictMirrorSignal) {
  const name = signal.name && signal.name !== signal.key ? `${signal.name} (${signal.key})` : signal.key;
  return [signal.resourcePath || signal.resourceId, name, signal.unit, `${signal.id.slice(0, 8)}…`].filter(Boolean).join(' · ');
}

export function isActiveStrictSignal(signal: StrictMirrorSignal): boolean {
  return String(signal.status || '').trim().toUpperCase() === 'ACTIVE';
}

/** Active mirrored signals of this origin whose unit exactly matches the required strict unit. */
export function eligibleMirrorSignals(
  mirror: StrictMirrorSnapshot | undefined,
  originId: string,
  expectedUnit: string,
): StrictMirrorSignal[] {
  const origin = normalizeStrictId(originId);
  if (!mirror || mirror.originInstallationId !== origin) return [];
  const unit = String(expectedUnit || '').trim();
  if (!unit) return [];
  return mirror.signals
    .filter((s) => isStrictUuid(s.id) && isActiveStrictSignal(s) && s.unit === unit)
    .sort((a, b) => (a.name || a.key).localeCompare(b.name || b.key, undefined, { numeric: true }) || a.id.localeCompare(b.id));
}

export function findMirrorSignal(mirror: StrictMirrorSnapshot | undefined, signalId: string): StrictMirrorSignal | undefined {
  const id = normalizeStrictId(signalId);
  if (!mirror || !id) return undefined;
  return mirror.signals.find((s) => s.id === id);
}

export function addStrictOrigin(draft: StrictDraft): StrictDraft {
  if (draft.factories.length >= STRICT_MAX_ORIGINS) return draft;
  return { ...draft, factories: [...draft.factories, emptyFactoryDraft()] };
}

export function removeStrictOrigin(draft: StrictDraft, index: number): StrictDraft {
  if (draft.factories.length <= STRICT_MIN_ORIGINS || !draft.factories[index]) return draft;
  return { ...draft, factories: draft.factories.filter((_, i) => i !== index) };
}

/** Sanitize a factory label into the backend's strict factory key alphabet; empty when nothing remains. */
export function sanitizeStrictFactoryKey(label: string): string {
  const cleaned = String(label || '')
    .trim()
    .replace(/[^A-Za-z0-9_.-]+/g, '_')
    .replace(/^[_.-]+|[_.-]+$/g, '')
    .slice(0, 64);
  return STRICT_FACTORY_KEY_RE.test(cleaned) ? cleaned : '';
}

/** Editable default factory key derived from the selected Edge label, unique across the selected origins. */
export function suggestedFactoryKey(label: string, existingKeys: string[], index: number): string {
  const base = sanitizeStrictFactoryKey(label) || `source_${index + 1}`;
  const taken = new Set(existingKeys.filter(Boolean));
  let candidate = base;
  let n = 2;
  while (taken.has(candidate)) {
    const suffix = `_${n++}`;
    candidate = `${base.slice(0, 64 - suffix.length)}${suffix}`;
  }
  return candidate;
}

/** Select an origin for one factory; clears its bound signals and suggests a key when still automatic. */
export function withStrictOrigin(draft: StrictDraft, index: number, originId: string, origins: StrictOriginOption[]): StrictDraft {
  const target = draft.factories[index];
  if (!target) return draft;
  const normalized = normalizeStrictId(originId);
  if (normalized === normalizeStrictId(target.originId)) return draft;
  const oldOrigin = origins.find((o) => o.originInstallationId === normalizeStrictId(target.originId));
  const newOrigin = origins.find((o) => o.originInstallationId === normalized);
  const otherKeys = draft.factories.filter((_f, i) => i !== index).map((f) => f.key.trim()).filter(Boolean);
  const oldSuggestion = oldOrigin ? suggestedFactoryKey(oldOrigin.label, otherKeys, index) : '';
  const autoKey = !target.key.trim() || (oldSuggestion !== '' && target.key === oldSuggestion);
  const nextKey = autoKey ? (normalized ? suggestedFactoryKey(newOrigin?.label || '', otherKeys, index) : '') : target.key;
  const factories = draft.factories.map((f, i) =>
    i === index
      ? { ...f, key: nextKey, originId: normalized, productionRateSignalId: '', powerSignalId: '' }
      : { ...f },
  );
  return { ...draft, factories };
}

export function withStrictSignal(draft: StrictDraft, index: number, role: StrictSignalRole, signalId: string): StrictDraft {
  const value = normalizeStrictId(signalId);
  return {
    ...draft,
    factories: draft.factories.map((f, i) => {
      if (i !== index) return { ...f };
      return role === 'production' ? { ...f, productionRateSignalId: value } : { ...f, powerSignalId: value };
    }),
  };
}

/**
 * Output field keys produced by the strict runtime (models_engine.evaluate_strict_model):
 * `${factory_key}_production_rate` and `${factory_key}_power`; factory keys are used verbatim
 * without adding any implicit prefix.
 */
export function strictOutputKeys(spec: StrictSpec): string[] {
  const keys: string[] = [];
  spec.factories.forEach((f) => {
    keys.push(`${f.key}_production_rate`, `${f.key}_power`);
  });
  keys.push(...STRICT_FIXED_OUTPUT_KEYS);
  return keys;
}

function strictSignalRef(signalId: string, index: CatalogIndex | null): string {
  const fromCatalog = index ? signalRef(index, signalId) : null;
  return fromCatalog || `{{sig:${normalizeStrictId(signalId)}}}`;
}

/**
 * Output field definitions matching the strict evaluator's body keys. Per-factory fields map the bound
 * signals; aggregate/metadata rules keep the body spec valid and editable (the strict evaluator
 * supplies the authoritative values every second, including nulls with reason and coverage).
 */
export function strictOutputFieldSpecs(spec: StrictSpec, index: CatalogIndex | null): StrictOutputFieldSpec[] {
  if (!spec || spec.factories.length < STRICT_MIN_ORIGINS || spec.factories.length > STRICT_MAX_ORIGINS) return [];
  const refs = spec.factories.map((f) => ({
    rate: strictSignalRef(f.production_rate_signal_id, index),
    power: strictSignalRef(f.power_signal_id, index),
  }));
  const specs: StrictOutputFieldSpec[] = [];
  spec.factories.forEach((f) => {
    specs.push(
      {
        key: `${f.key}_production_rate`,
        mode: 'mapping',
        valueType: 'float',
        signalId: normalizeStrictId(f.production_rate_signal_id),
      },
      {
        key: `${f.key}_power`,
        mode: 'mapping',
        valueType: 'float',
        signalId: normalizeStrictId(f.power_signal_id),
      },
    );
  });
  // Preserve original expression text for existing drafts. Grouping all
  // rates before powers also keeps the order of the timestamp inputs stable.
  const rates = refs.map(r => r.rate);
  const powers = refs.map(r => r.power);
  const all = [...rates, ...powers];
  const sum = (items: string[]) => items.map(item => `(${item})`).join(' + ');
  const missing = all.map(item => `isnull(${item})`).join(' or ');
  const validCount = refs.map(({ rate, power }) => `if(isnull(${rate}) or isnull(${power}), 0, 1)`).join(' + ');
  specs.push(
    { key: 'total_production_rate', mode: 'calculated', valueType: 'float', exprText: sum(rates) },
    { key: 'total_power', mode: 'calculated', valueType: 'float', exprText: sum(powers) },
    {
      key: 'specific_energy_rate',
      mode: 'calculated',
      valueType: 'float',
      exprText: `(${sum(powers)}) / (${sum(rates)})`,
    },
    { key: 'status', mode: 'calculated', valueType: 'string', exprText: `if(${missing}, 'INCOMPLETE', 'VALID')` },
    { key: 'reason', mode: 'calculated', valueType: 'string', exprText: `if(${missing}, 'STRICT_INCOMPLETE', null)` },
    { key: 'evaluated_at', mode: 'calculated', valueType: 'timestamp', exprText: 'now()' },
    { key: 'publish_timestamp', mode: 'calculated', valueType: 'timestamp', exprText: 'now()' },
    {
      key: 'source_timestamp',
      mode: 'calculated',
      valueType: 'timestamp',
      exprText: `latest_ts(${all.join(', ')})`,
    },
    {
      key: 'coverage',
      mode: 'calculated',
      valueType: 'string',
      exprText: `concat(str(${validCount}), '/${refs.length}')`,
    },
    { key: 'inputs', mode: 'calculated', valueType: 'json', exprText: 'null' },
  );
  return specs;
}

function strictFieldMatches(field: FieldNode, desired: StrictOutputFieldSpec): boolean {
  if (field.key !== desired.key || field.mode !== desired.mode || field.valueType !== desired.valueType) return false;
  if (desired.mode === 'mapping') return field.signalId === (desired.signalId || '');
  return field.exprText === (desired.exprText || '') && !field.missing;
}

function buildStrictOutputField(desired: StrictOutputFieldSpec, existing?: FieldNode): FieldNode {
  if (existing) {
    return {
      ...existing,
      key: desired.key,
      mode: desired.mode,
      valueType: desired.valueType,
      signalId: desired.signalId || '',
      exprRaw: '',
      exprText: desired.exprText || '',
      exprEdited: desired.mode === 'calculated',
      refDisplay: '',
      refTooltip: '',
      missing: false,
      missingReason: '',
    };
  }
  if (desired.mode === 'mapping') {
    return newField(desired.key, { mode: 'mapping', valueType: desired.valueType, signalId: desired.signalId || '' });
  }
  return newRule(desired.key, desired.exprText || '', desired.valueType);
}

/**
 * Create/update the strict output fields in the body root while preserving unrelated body fields.
 * Fields for a previous strict factory key are removed when keys change; no-op when already in sync.
 */
export function syncStrictOutputFields(
  root: ContainerNode,
  previous: StrictSpec | undefined,
  next: StrictSpec | undefined,
  index: CatalogIndex | null,
): ContainerNode {
  if (!next) return root;
  const desired = strictOutputFieldSpecs(next, index);
  if (!desired.length) return root;
  const managed = new Set<string>([...strictOutputKeys(next), ...(previous ? strictOutputKeys(previous) : [])]);
  const existingByKey = new Map<string, FieldNode>();
  root.children.forEach((child) => {
    if (managed.has(child.key) && !isContainer(child)) existingByKey.set(child.key, child);
  });
  const desiredNodes = desired.map((item) => {
    const existing = existingByKey.get(item.key);
    return existing && strictFieldMatches(existing, item) ? existing : buildStrictOutputField(item, existing);
  });
  const children: BodyNode[] = [];
  let inserted = false;
  for (const child of root.children) {
    if (managed.has(child.key)) {
      if (!inserted) {
        children.push(...desiredNodes);
        inserted = true;
      }
      continue;
    }
    children.push(child);
  }
  if (!inserted) children.push(...desiredNodes);
  const unchanged = children.length === root.children.length && children.every((node, i) => node === root.children[i]);
  return unchanged ? root : { ...root, children };
}

/**
 * Validate the strict creation draft against confirmed origins and their mirrored signals.
 * `spec` is returned whenever the shape/format is complete, even if origin/unit/mirror checks block it.
 */
export function evaluateStrictDraft(draft: StrictDraft, ctx: StrictValidationContext): StrictDraftValidation {
  if (!draft.enabled) {
    return { enabled: false, valid: true, pending: false, issues: [], outputKeys: [] };
  }
  const issues: StrictDraftIssue[] = [];
  let pending = false;
  const productionUnit = String(draft.productionUnit ?? '').trim();
  const powerUnit = String(draft.powerUnit ?? '').trim();
  const specificEnergyUnit = String(draft.specificEnergyUnit ?? '').trim();
  const checkUnit = (value: string, label: string) => {
    if (!value) issues.push({ code: 'STRICT_UNIT_REQUIRED', role: 'unit', message: `${label} is required.` });
    else if (value.length > 32) issues.push({ code: 'STRICT_UNIT_INVALID', role: 'unit', message: `${label} must be at most 32 characters.` });
  };
  checkUnit(productionUnit, 'Production rate unit');
  checkUnit(powerUnit, 'Power unit');
  checkUnit(specificEnergyUnit, 'Specific energy unit');
  const unitsOk =
    productionUnit.length > 0 &&
    productionUnit.length <= 32 &&
    powerUnit.length > 0 &&
    powerUnit.length <= 32 &&
    specificEnergyUnit.length > 0 &&
    specificEnergyUnit.length <= 32;

  const factories = Array.isArray(draft.factories) ? draft.factories : [];
  if (factories.length < STRICT_MIN_ORIGINS) {
    issues.push({ code: 'STRICT_TWO_FACTORIES', role: 'global', message: 'Select at least two distinct Edge origins.' });
  } else if (factories.length > STRICT_MAX_ORIGINS) {
    issues.push({ code: 'STRICT_ORIGIN_LIMIT', role: 'global', message: `Choose at most ${STRICT_MAX_ORIGINS} Edge origins.` });
  }
  if (ctx.originsLoading) pending = true;
  if (ctx.originsError) {
    issues.push({
      code: 'STRICT_ORIGINS_UNAVAILABLE',
      role: 'global',
      message: `Could not load confirmed Edge origins: ${ctx.originsError}`,
    });
  }

  const confirmedByOrigin = new Map<string, StrictOriginOption>();
  ctx.originOptions.forEach((option) => {
    const id = normalizeStrictId(option.originInstallationId);
    if (id && !confirmedByOrigin.has(id)) confirmedByOrigin.set(id, option);
  });
  const fixedKeys = new Set<string>(STRICT_FIXED_OUTPUT_KEYS);
  const seenKeys = new Set<string>();
  const seenOrigins = new Set<string>();
  const seenSignals = new Set<string>();
  const shapeFactories: StrictFactorySpec[] = [];

  for (let i = 0; i < Math.min(STRICT_MAX_ORIGINS, factories.length); i += 1) {
    const f = factories[i] || emptyFactoryDraft();
    const key = typeof f.key === 'string' ? f.key : '';
    let keyOk = true;
    if (!key.trim()) {
      issues.push({ code: 'STRICT_KEY_REQUIRED', factoryIndex: i, role: 'key', message: 'An output prefix is required.' });
      keyOk = false;
    } else if (!STRICT_FACTORY_KEY_RE.test(key)) {
      issues.push({
        code: 'STRICT_KEY_INVALID',
        factoryIndex: i,
        role: 'key',
        message: 'Output prefix must be 1–64 letters, digits, underscore, dot or dash.',
      });
      keyOk = false;
    } else if (seenKeys.has(key)) {
      issues.push({ code: 'STRICT_KEY_DUPLICATE', factoryIndex: i, role: 'key', message: 'Output prefixes must be different.' });
      keyOk = false;
    } else if (fixedKeys.has(`${key}_production_rate`) || fixedKeys.has(`${key}_power`)) {
      issues.push({
        code: 'STRICT_KEY_OUTPUT_CONFLICT',
        factoryIndex: i,
        role: 'key',
        message: 'This prefix collides with a generated summary output field. Choose another key.',
      });
      keyOk = false;
    } else {
      seenKeys.add(key);
    }

    const originRaw = typeof f.originId === 'string' ? f.originId.trim() : '';
    const origin = normalizeStrictId(originRaw);
    let originOk = true;
    if (!originRaw) {
      issues.push({ code: 'STRICT_ORIGIN_REQUIRED', factoryIndex: i, role: 'origin', message: 'Select a confirmed Edge origin.' });
      originOk = false;
    } else if (!isStrictUuid(origin)) {
      issues.push({
        code: 'STRICT_ORIGIN_INVALID',
        factoryIndex: i,
        role: 'origin',
        message: 'Origin must be a stable installation UUID.',
      });
      originOk = false;
    } else if (seenOrigins.has(origin)) {
      issues.push({
        code: 'STRICT_ORIGIN_DUPLICATE',
        factoryIndex: i,
        role: 'origin',
        message: 'Choose a different Edge origin for each source.',
      });
      originOk = false;
    } else {
      seenOrigins.add(origin);
    }

    const readSignal = (role: StrictSignalRole, rawValue: string): string | null => {
      const raw = typeof rawValue === 'string' ? rawValue : '';
      const sid = normalizeStrictId(raw);
      if (!raw.trim()) {
        issues.push({
          code: role === 'production' ? 'STRICT_PRODUCTION_REQUIRED' : 'STRICT_POWER_REQUIRED',
          factoryIndex: i,
          role,
          message: role === 'production' ? 'Select a production-rate signal.' : 'Select a power signal.',
        });
        return null;
      }
      if (!isStrictUuid(sid)) {
        issues.push({
          code: role === 'production' ? 'STRICT_PRODUCTION_INVALID' : 'STRICT_POWER_INVALID',
          factoryIndex: i,
          role,
          message: 'Signal must be a stable signal UUID.',
        });
        return null;
      }
      if (seenSignals.has(sid)) {
        issues.push({
          code: 'STRICT_SIGNAL_DUPLICATE',
          factoryIndex: i,
          role,
          message: 'Use a different signal for every input.',
        });
        return null;
      }
      seenSignals.add(sid);
      return sid;
    };
    const rateSid = readSignal('production', f.productionRateSignalId);
    const powerSid = readSignal('power', f.powerSignalId);

    if (keyOk && originOk && rateSid && powerSid && unitsOk) {
      shapeFactories.push({
        key,
        origin_installation_id: origin,
        production_rate_signal_id: rateSid,
        power_signal_id: powerSid,
      });
    }

    if (!originOk) continue;
    if (ctx.originsLoading || ctx.originsError) continue;
    if (!confirmedByOrigin.has(origin)) {
      issues.push({
        code: 'STRICT_ORIGIN_UNCONFIRMED',
        factoryIndex: i,
        role: 'origin',
        message: 'Origin is not a confirmed Edge origin.',
      });
      continue;
    }
    const mirrorError = ctx.mirrorErrors[origin];
    const mirror = ctx.mirrors[origin];
    if (mirrorError) {
      issues.push({
        code: 'STRICT_MIRROR_UNAVAILABLE',
        factoryIndex: i,
        role: 'origin',
        message: `Could not load mirrored signals for this origin: ${mirrorError}`,
      });
      continue;
    }
    if (ctx.mirrorLoading[origin] || !mirror) {
      pending = true;
      continue;
    }
    if (mirror.originInstallationId !== origin) {
      issues.push({
        code: 'STRICT_MIRROR_MISMATCH',
        factoryIndex: i,
        role: 'origin',
        message: 'Mirrored signals response does not belong to the selected origin.',
      });
      continue;
    }
    const checkBoundSignal = (role: StrictSignalRole, sid: string | null, expectedUnit: string) => {
      if (!sid) return;
      const signal = findMirrorSignal(mirror, sid);
      if (!signal) {
        issues.push({
          code: 'STRICT_SIGNAL_NOT_MIRRORED',
          factoryIndex: i,
          role,
          message: 'Selected signal is not mirrored by this confirmed Edge origin.',
        });
        return;
      }
      if (!isActiveStrictSignal(signal)) {
        issues.push({
          code: 'STRICT_SIGNAL_INACTIVE',
          factoryIndex: i,
          role,
          message: 'Selected signal must be active on the Edge.',
        });
      }
      if (signal.unit !== expectedUnit) {
        issues.push({
          code: 'STRICT_UNIT_MISMATCH',
          factoryIndex: i,
          role,
          message: `Signal unit ${signal.unit === null ? '(none)' : `"${signal.unit}"`} does not match required "${expectedUnit}".`,
        });
      }
    };
    checkBoundSignal('production', rateSid, productionUnit);
    checkBoundSignal('power', powerSid, powerUnit);
  }

  let spec: StrictSpec | undefined;
  if (unitsOk && factories.length >= STRICT_MIN_ORIGINS && factories.length <= STRICT_MAX_ORIGINS && shapeFactories.length === factories.length) {
    spec = {
      mode: 'multi_edge_summary',
      production_unit: productionUnit,
      power_unit: powerUnit,
      specific_energy_unit: specificEnergyUnit,
      factories: shapeFactories,
    };
  }
  const valid = Boolean(spec) && !pending && issues.length === 0;
  return {
    enabled: true,
    valid,
    pending,
    issues,
    spec,
    outputKeys: spec ? strictOutputKeys(spec) : [],
  };
}
