/**
 * Turns raw audit events (GET /api/v1/audit-events) into short, human-readable sentences.
 * Names are resolved from the lookup tables the caller passes in; raw codes are never shown
 * when a name is known.
 */

export interface AuditRow {
  id: string;
  event_type: string;
  actor_id?: string | null;
  entity_type?: string | null;
  entity_id?: string | null;
  before_json?: Record<string, unknown> | null;
  after_json?: Record<string, unknown> | null;
  occurred_at: string;
  severity?: string | null;
}

export interface AuditLookups {
  /** id -> display name, for any entity kind (resources, connections, signals, edges, models, templates). */
  names: Map<string, string>;
  /** Id of the signed-in administrator, shown as "You". */
  currentActorId?: string;
  currentActorName?: string;
}

export interface AuditText {
  actor: string;
  /** Sentence without the actor, e.g. "archived Line 1". */
  action: string;
  /** Optional second line with the most useful detail. */
  detail?: string;
  tone: 'info' | 'warning' | 'error' | 'success';
}

type Verb = { verb: string; noun?: string; system?: boolean; tone?: AuditText['tone'] };

/**
 * One entry per event type the Center records (grep `event_type=` in apps/center/src). The sentence is
 * "<actor> <verb> <target>", e.g. "You archived Line 1". The dynamic SIGNAL_BULK_<ACTION> types and the
 * template "apply" summary are composed in describeAudit.
 */
const EVENTS: Record<string, Verb> = {
  RESOURCE_CREATE: { verb: 'added', noun: 'resource' },
  RESOURCE_UPDATE: { verb: 'updated', noun: 'resource' },
  RESOURCE_MOVE: { verb: 'moved', noun: 'resource' },
  RESOURCE_INSERT: { verb: 'inserted a hierarchy level at', noun: 'resource' },
  RESOURCE_PROMOTE: { verb: 'archived', noun: 'resource', tone: 'warning' },
  RESOURCE_DELETE: { verb: 'permanently deleted', noun: 'resource', tone: 'warning' },
  RESOURCE_DELETE_LINEAGE: { verb: 'recorded containment history for', noun: 'resource' },
  RESOURCE_REFERENCE_ADD: { verb: 'added a reference on', noun: 'resource' },
  RESOURCE_REFERENCE_REMOVE: { verb: 'removed a reference from', noun: 'resource' },
  RESOURCE_ATTRIBUTE_RESET: { verb: 'reset an inherited property on', noun: 'resource' },
  RESOURCE_CLONE: { verb: 'created a copy as', noun: 'resource' },
  RESOURCE_ARCHIVE: { verb: 'archived', noun: 'resource', tone: 'warning' },
  RESOURCE_RESTORE: { verb: 'restored', noun: 'resource', tone: 'success' },
  SITE_CREATE: { verb: 'added site', noun: '' },
  TYPE_CREATE: { verb: 'added resource type', noun: '' },
  HIERARCHY_DRAFT: { verb: 'saved hierarchy template', noun: '' },
  SIGNAL_BULK: { verb: 'added signals to', noun: 'resource' },
  SIGNAL_UPDATE: { verb: 'updated signal', noun: '' },
  SIGNAL_DELETE: { verb: 'deleted signal', noun: '', tone: 'warning' },
  CONNECTION_CREATE: { verb: 'added connection', noun: '' },
  CONNECTION_UPDATE: { verb: 'updated connection', noun: '' },
  CONNECTION_PAUSE: { verb: 'paused connection', noun: '', tone: 'warning' },
  CONNECTION_RESUME: { verb: 'resumed connection', noun: '', tone: 'success' },
  CONNECTION_ARCHIVE: { verb: 'deleted connection', noun: '', tone: 'warning' },
  CONNECTION_DEGRADED: { verb: 'stopped receiving data from connection', noun: '', system: true, tone: 'warning' },
  CONNECTION_RECOVERED: { verb: 'resumed receiving data from connection', noun: '', system: true, tone: 'success' },
  CAPTURE_REQUEST: { verb: 'captured a sample from', noun: 'connection' },
  COMMISSION_REQUEST: { verb: 'tested connection', noun: '' },
  COMMISSION_FAILED: { verb: 'could not finish a connection test', noun: '', system: true, tone: 'error' },
  CONFIG_PUBLISH: { verb: 'sent a new configuration to collector', noun: '' },
  EDGE_CREATE: { verb: 'registered collector', noun: '' },
  EDGE_RENAME: { verb: 'renamed collector', noun: '' },
  EDGE_DELETE: { verb: 'removed collector', noun: '', tone: 'warning' },
  EDGE_ENROLL_TOKEN: { verb: 'issued an enrollment token for collector', noun: '' },
  EDGE_OFFLINE: { verb: 'lost contact with collector', noun: '', system: true, tone: 'error' },
  EDGE_ONLINE: { verb: 'reconnected to collector', noun: '', system: true, tone: 'success' },
  DATA_MODEL_CREATED: { verb: 'created data model', noun: '' },
  DATA_MODEL_UPDATED: { verb: 'updated data model', noun: '' },
  DATA_MODEL_DELETED: { verb: 'deleted data model', noun: '', tone: 'warning' },
  DATA_MODEL_PAUSED: { verb: 'paused data model', noun: '' },
  DATA_MODEL_RESUMED: { verb: 'resumed data model', noun: '', tone: 'success' },
  DATA_MODEL_DUPLICATED: { verb: 'duplicated a data model as', noun: '' },
  // Data Model v1 events, kept so older activity rows still read well.
  OUTPUT_GROUP_DRAFT: { verb: 'created data model', noun: '' },
  OUTPUT_GROUP_UPDATE: { verb: 'updated data model', noun: '' },
  OUTPUT_GROUP_DELETE: { verb: 'archived data model', noun: '', tone: 'warning' },
  OUTPUT_GROUP_PUBLISH: { verb: 'published data model', noun: '', tone: 'success' },
  OUTPUT_GROUP_UNPUBLISH: { verb: 'unpublished data model', noun: '' },
  OUTPUT_GROUP_DUPLICATE: { verb: 'duplicated a data model as', noun: '' },
  MODEL_TEMPLATE_CREATE: { verb: 'created data model template', noun: '' },
  MODEL_TEMPLATE_UPDATE: { verb: 'updated data model template', noun: '' },
  MODEL_TEMPLATE_DELETE: { verb: 'deleted data model template', noun: '', tone: 'warning' },
  MODEL_TEMPLATE_APPLY: { verb: 'created data models from template', noun: '' },
  FORMULA_DRAFT: { verb: 'saved a calculated signal draft', noun: '' },
  FORMULA_PUBLISH: { verb: 'published a calculated signal', noun: '' },
  RETENTION_CREATE: { verb: 'created a retention policy', noun: '' },
  RETENTION_ENABLE: { verb: 'enabled a retention policy', noun: '' },
  RETENTION_EXECUTE: { verb: 'ran a retention policy', noun: '' },
  DASHBOARD_CREATE: { verb: 'created dashboard', noun: '' },
  DASHBOARD_DRAFT: { verb: 'saved dashboard', noun: '' },
  DASHBOARD_PUBLISH: { verb: 'published dashboard', noun: '' },
  DASHBOARD_DUPLICATE_FROM_EDGE: { verb: 'copied an Edge dashboard as', noun: '' },
  // Storage model objects.
  STORAGE_DESIGN_CREATED: { verb: 'created storage object', noun: '' },
  STORAGE_DESIGN_UPDATED: { verb: 'updated storage object', noun: '' },
  STORAGE_DESIGN_PUBLISHED: { verb: 'published storage object', noun: '', tone: 'success' },
  STORAGE_DESIGN_PAUSED: { verb: 'paused recording on storage object', noun: '', tone: 'warning' },
  STORAGE_DESIGN_RESUMED: { verb: 'resumed recording on storage object', noun: '', tone: 'success' },
  STORAGE_DESIGN_ARCHIVED: { verb: 'archived storage object', noun: '', tone: 'warning' },
  STORAGE_DESIGN_RESTORED: { verb: 'restored storage object', noun: '', tone: 'success' },
  // Edge / fleet replication.
  EDGE_CONNECTED_TO_CENTER: { verb: 'connected this Edge to Center', noun: '' },
  EDGE_DISCONNECTED: { verb: 'disconnected this Edge from Center', noun: '', tone: 'warning' },
  EDGE_PAIR_INITIATED: { verb: 'started Edge pairing', noun: '' },
  EDGE_SHARING_UPDATED: { verb: 'updated the Edge sharing scope', noun: '' },
  EDGE_SYNC_PAUSED: { verb: 'paused Edge sync', noun: '', tone: 'warning' },
  EDGE_MOUNT_UPDATED: { verb: 'updated the hierarchy mount of', noun: 'Edge node' },
  EDGE_MOUNT_DETACHED: { verb: 'detached from the hierarchy', noun: 'Edge node', tone: 'warning' },
  FLEET_EDGE_UPDATED: { verb: 'updated Edge node', noun: '' },
  FLEET_EDGE_PAUSED: { verb: 'paused sync for Edge node', noun: '', tone: 'warning' },
  FLEET_EDGE_REVOKED: { verb: 'revoked the trust of Edge node', noun: '', tone: 'error' },
  FLEET_CREDENTIAL_ROTATED: { verb: 'rotated the Edge credential', noun: '' },
  SYNC_POLICY_SAVED: { verb: 'saved the synchronization policy', noun: '' },
  BACKFILL_CREATED: { verb: 'started a backfill job', noun: '' },
  PAIRING_CODE_CREATED: { verb: 'generated a pairing code', noun: '' },
  PAIRING_CODE_REVOKED: { verb: 'revoked the pairing code', noun: '', tone: 'warning' },
  INSTALLATION_SETUP: { verb: 'completed the installation setup', noun: '', tone: 'success' },
  INSTALLATION_SETTINGS_UPDATED: { verb: 'updated the installation settings', noun: '' },
  CAPABILITY_DENIED: { verb: 'was denied an action', noun: '', system: true, tone: 'warning' },
  EPOCH_FENCED_DROP: { verb: 'dropped late data from an older epoch', noun: '', system: true, tone: 'warning' },
  INGEST_REJECTED: { verb: 'rejected incoming data from collector', noun: '', system: true, tone: 'warning' },
  AUTH_LOGIN: { verb: 'signed in', noun: '' },
  ADMIN_BOOTSTRAP: { verb: 'created the administrator account', noun: '' },
  AUTH_RESET_REQUESTED: { verb: 'requested a password reset', noun: '' },
  AUTH_RESET_COMPLETED: { verb: 'reset the password', noun: '', tone: 'success' },
  REVERT_TO_ZERO: { verb: 'reset the installation', noun: '', tone: 'warning' },
  MAIL_FAILED: { verb: 'could not send an email', noun: '', system: true, tone: 'error' },
};

/** Events whose sentence never names a target (the entity is the account, a job or an unnamed record). */
const NO_TARGET = new Set([
  'AUTH_LOGIN',
  'ADMIN_BOOTSTRAP',
  'AUTH_RESET_REQUESTED',
  'AUTH_RESET_COMPLETED',
  'REVERT_TO_ZERO',
  'MAIL_FAILED',
  'COMMISSION_FAILED',
  'FORMULA_DRAFT',
  'FORMULA_PUBLISH',
  'RETENTION_CREATE',
  'RETENTION_ENABLE',
  'RETENTION_EXECUTE',
  // Events about this installation or a token, not about a named resource.
  'EDGE_CONNECTED_TO_CENTER',
  'EDGE_DISCONNECTED',
  'EDGE_PAIR_INITIATED',
  'EDGE_SHARING_UPDATED',
  'EDGE_SYNC_PAUSED',
  'FLEET_CREDENTIAL_ROTATED',
  'SYNC_POLICY_SAVED',
  'BACKFILL_CREATED',
  'PAIRING_CODE_CREATED',
  'PAIRING_CODE_REVOKED',
  'INSTALLATION_SETUP',
  'INSTALLATION_SETTINGS_UPDATED',
  'CAPABILITY_DENIED',
  'EPOCH_FENCED_DROP',
  'INGEST_REJECTED',
]);

/** Events about the session or the account; they are noise in an asset change log. */
export const ACCOUNT_EVENTS = new Set([
  'AUTH_LOGIN',
  'ADMIN_BOOTSTRAP',
  'AUTH_RESET_REQUESTED',
  'AUTH_RESET_COMPLETED',
]);

function str(value: unknown): string {
  return value == null ? '' : String(value);
}

function humanize(code: string): string {
  return code.toLowerCase().replace(/_/g, ' ').replace(/\s+/g, ' ').trim();
}

/** Trim the stray quotes/space a raw payload value can carry. */
function clean(value: string): string {
  return value.replace(/^["'\s]+|["'\s]+$/g, '');
}

/**
 * Nouns an unmapped audit code can name. An event the Center adds later still reads like a
 * sentence ("archived a dashboard") instead of echoing its raw code.
 */
const ENTITY_NOUNS: Record<string, string> = {
  DATA_MODEL: 'data model',
  MODEL_TEMPLATE: 'data model template',
  MODEL: 'model',
  OUTPUT_GROUP: 'data model',
  STORAGE_DESIGN: 'storage object',
  STORAGE_OBJECT: 'storage object',
  STORAGE: 'storage',
  RESOURCE_TYPE: 'resource type',
  TYPE: 'resource type',
  RESOURCE: 'resource',
  SITE: 'site',
  SIGNAL: 'signal',
  CONNECTION: 'connection',
  DASHBOARD: 'dashboard',
  TEMPLATE: 'template',
  FLEET: 'Edge node',
  EDGE: 'Edge node',
  ADMIN: 'administrator',
  USER: 'administrator',
  REPORT: 'report',
  ALARM: 'alarm rule',
  BACKFILL: 'backfill job',
  PAIRING_CODE: 'pairing code',
  RETENTION: 'retention policy',
  INSTALLATION: 'installation',
  CAPABILITY: 'permission',
  POLICY: 'policy',
};

/** Action tokens looked for inside an unmapped code, so the entity name can be read off it. */
const ACTION_TOKENS = new Set([
  'CREATE',
  'CREATED',
  'UPDATE',
  'UPDATED',
  'DELETE',
  'DELETED',
  'ARCHIVE',
  'ARCHIVED',
  'RESTORE',
  'RESTORED',
  'MOVE',
  'MOVED',
  'PAUSE',
  'PAUSED',
  'RESUME',
  'RESUMED',
  'PUBLISH',
  'PUBLISHED',
  'UNPUBLISH',
  'UNPUBLISHED',
  'DUPLICATE',
  'DUPLICATED',
  'SAVE',
  'SAVED',
  'APPLY',
  'APPLIED',
  'ENABLE',
  'ENABLED',
  'DISABLE',
  'DISABLED',
  'REVOKE',
  'REVOKED',
  'ROTATE',
  'ROTATED',
  'ATTACH',
  'ATTACHED',
  'DETACH',
  'DETACHED',
  'ASSIGN',
  'ASSIGNED',
  'GRANT',
  'GRANTED',
  'EXPORT',
  'EXPORTED',
  'IMPORT',
  'IMPORTED',
  'START',
  'STARTED',
  'STOP',
  'STOPPED',
  'CANCEL',
  'CANCELLED',
  'RETRY',
  'RESET',
  'TEST',
  'TESTED',
  'RUN',
  'SET',
  'RENAME',
  'RENAMED',
  'CONNECT',
  'CONNECTED',
  'DISCONNECT',
  'DISCONNECTED',
  'LINK',
  'UNLINK',
  'INITIATE',
  'INITIATED',
  'COPY',
  'CLONE',
  'CLONED',
  'VALIDATE',
  'VALIDATED',
  'APPROVE',
  'APPROVED',
  'REJECT',
  'REJECTED',
]);

const IRREGULAR_VERBS: Record<string, string> = {
  run: 'ran',
  set: 'set',
  put: 'put',
  reset: 'reset',
  send: 'sent',
  build: 'built',
  make: 'made',
  read: 'read',
  bind: 'bound',
  sync: 'synced',
  undo: 'undid',
};

/** Past tense of an action word ("archive" -> "archived", "apply" -> "applied"). */
function pastTense(word: string): string {
  const key = clean(word).toLowerCase();
  if (!key) return 'changed';
  if (IRREGULAR_VERBS[key]) return IRREGULAR_VERBS[key];
  if (key.endsWith('e')) return `${key}d`;
  if (/[^aeiou]y$/.test(key)) return `${key.slice(0, -1)}ied`;
  return `${key}ed`;
}

function article(noun: string): string {
  return /^[aeiou]/i.test(noun) ? 'an' : 'a';
}

function humanNoun(code: string): string {
  return ENTITY_NOUNS[code] ?? humanize(code);
}

/**
 * Sentence for a code the EVENTS table does not name: the action token becomes a past-tense verb and
 * the leading tokens name the object, e.g. `DASHBOARD_ARCHIVE` -> "archived a dashboard".
 */
function describeUnknownEvent(eventType: string, target: string): string {
  const tokens = eventType.split('_').filter(Boolean);
  if (tokens.length === 0) return target ? `changed ${target}` : 'made a change';
  const actionIndex = tokens.findIndex((token) => ACTION_TOKENS.has(token));
  const withTarget = (verb: string, entity: string) =>
    entity ? `${verb} ${entity}${target ? ` ${target}` : ''}` : target ? `${verb} ${target}` : verb;
  if (actionIndex === -1) {
    const verb = pastTense(tokens[0]);
    const entity = tokens.length > 1 ? humanize(tokens.slice(1).join(' ')) : '';
    return withTarget(verb, entity);
  }
  const verb = pastTense(tokens[actionIndex]);
  const entityCode = tokens.slice(0, actionIndex).join('_');
  const entity = entityCode ? humanNoun(entityCode) : '';
  if (!entity) return withTarget(verb, '');
  return target ? `${verb} ${entity} ${target}` : `${verb} ${article(entity)} ${entity}`;
}

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

function protocolLabel(value: string): string {
  const key = value.toLowerCase();
  if (key.includes('modbus')) return 'Modbus TCP';
  if (key.includes('opc')) return 'OPC UA';
  if (key.includes('mqtt')) return 'MQTT';
  if (key.includes('websocket') || key === 'ws') return 'WebSocket';
  if (key.includes('http')) return 'HTTP';
  return value;
}

/** A count stored as a number or as a list of ids. */
function countOf(value: unknown): number {
  if (Array.isArray(value)) return value.length;
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
}

/** Bookkeeping keys that never describe a user-visible change. */
const IGNORED_CHANGE_KEYS = new Set(['version', 'path_code', 'at', 'id', 'updated_at', 'source']);
const FIELD_LABEL: Record<string, string> = {
  description: 'description',
  properties: 'properties',
  attributes: 'properties',
  type_key: 'type',
  unit: 'unit',
  expected_interval_ms: 'expected interval',
  emit_policy: 're-publish interval',
  address: 'source address',
  address_json: 'source address',
  timestamp_node_id: 'source time node',
  timestamp_path: 'source time path',
};

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

/** 'renamed from "A" · code X → Y · description changed' for every field present in both payloads. */
function changeSummary(before: Record<string, unknown>, after: Record<string, unknown>, nameKey = 'name'): string | undefined {
  const parts: string[] = [];
  const keys = Array.from(new Set([...Object.keys(before), ...Object.keys(after)]));
  for (const key of keys) {
    if (IGNORED_CHANGE_KEYS.has(key) || !(key in before) || !(key in after) || same(before[key], after[key])) continue;
    if (key === nameKey) parts.unshift(`renamed from ${clean(str(before[key]))}`);
    else if (key === 'code') parts.push(`code ${clean(str(before.code))} → ${clean(str(after.code))}`);
    else parts.push(`${FIELD_LABEL[key] || humanize(key)} changed`);
  }
  return parts.length ? parts.join(' · ') : undefined;
}

function without(record: Record<string, unknown>, keys: string[]): Record<string, unknown> {
  return Object.fromEntries(Object.entries(record).filter(([key]) => !keys.includes(key)));
}

/** Verb per SIGNAL_BULK_<ACTION>; unknown actions fall back to a generic sentence. */
const BULK_VERB: Record<string, string> = {
  enable: 'resumed collection of',
  disable: 'paused collection of',
  delete: 'deleted',
  address: 'changed the source address of',
  edit_address: 'changed the source address of',
  update_address: 'changed the source address of',
  set_address: 'changed the source address of',
};

export function describeAudit(row: AuditRow, lookups: AuditLookups): AuditText {
  const eventType = str(row.event_type).toUpperCase();
  const spec = EVENTS[eventType];
  const before = (row.before_json || {}) as Record<string, unknown>;
  const after = (row.after_json || {}) as Record<string, unknown>;
  const entityId = str(row.entity_id);

  let actor: string;
  if (spec?.system || !row.actor_id) actor = 'System';
  else if (lookups.currentActorId && row.actor_id === lookups.currentActorId) actor = lookups.currentActorName || 'You';
  else actor = 'Administrator';

  // Best available display name for the target entity.
  const knownName = entityId ? lookups.names.get(entityId) : undefined;
  const payloadName = str(after.name) || str(after.display_name) || str(before.name) || str(before.display_name);
  let target = clean(knownName || payloadName);
  if (!target && entityId) {
    const code = str(after.code) || str(before.code) || str(after.key) || str(before.key);
    target = clean(code);
  }

  const tone = spec?.tone || (row.severity === 'ERROR' ? 'error' : row.severity === 'WARN' ? 'warning' : 'info');

  // Bulk signal actions: SIGNAL_BULK_ENABLE / _DISABLE / _DELETE and source address edits.
  if (!spec && eventType.startsWith('SIGNAL_BULK_')) {
    const action = str(after.action || eventType.slice('SIGNAL_BULK_'.length)).toLowerCase();
    const count = countOf(after.count ?? after.updated ?? after.ids ?? after.signal_ids);
    const verb = BULK_VERB[action] || pastTense(action);
    const amount = count > 0 ? plural(count, 'signal', 'signals') : 'several signals';
    return {
      actor,
      action: `${verb} ${amount}`,
      tone: action === 'delete' || action === 'disable' ? 'warning' : 'info',
    };
  }

  if (!spec) {
    // Unknown event type: the code is still turned into a sentence, e.g. 'calibrated sensor Line 1'.
    return { actor, action: describeUnknownEvent(eventType, target), tone };
  }

  if (eventType === 'MODEL_TEMPLATE_APPLY') {
    const created = countOf(after.created);
    const resources = countOf(after.resources);
    const fromTemplate = knownName ? `from template ${knownName}` : 'from a template';
    const published = Boolean(after.publish) && created > 0;
    const action =
      created > 0
        ? `created ${plural(created, 'data model', 'data models')} ${fromTemplate}${published ? ' and published them' : ''}`
        : `applied ${knownName ? `template ${knownName}` : 'a template'}; no data model was created`;
    const skipped = resources > created ? resources - created : 0;
    return {
      actor,
      action,
      detail: skipped > 0 ? `${plural(skipped, 'resource was', 'resources were')} skipped (model exists or signals are missing)` : undefined,
      tone: created > 0 ? 'success' : 'info',
    };
  }

  const noun = spec.noun === undefined ? '' : spec.noun;
  const targetText = NO_TARGET.has(eventType) ? '' : target || (noun ? `${article(noun)} ${noun}` : '');
  let action = targetText ? `${spec.verb} ${targetText}` : spec.verb;

  let detail: string | undefined;
  switch (eventType) {
    case 'RESOURCE_UPDATE':
      detail = changeSummary(before, after);
      break;
    case 'RESOURCE_MOVE': {
      const parentName = lookups.names.get(str(after.parent_id));
      detail = parentName ? `now under ${parentName}` : undefined;
      break;
    }
    case 'RESOURCE_INSERT': {
      const inserted = clean(str(after.new_resource_name)) || 'a hierarchy level';
      const placement = before.mode === 'wrap_resource' ? 'above' : before.mode === 'under_parent' ? 'under' : 'at';
      action = `inserted ${inserted} ${placement} ${targetText}`;
      break;
    }
    case 'RESOURCE_PROMOTE':
    case 'RESOURCE_DELETE': {
      const promoted = countOf(after.promoted_children);
      if (promoted > 0) detail = `Promoted ${plural(promoted, 'direct child', 'direct children')}`;
      break;
    }
    case 'RESOURCE_REFERENCE_ADD': {
      const referenceName = lookups.names.get(str(after.target_id)) || clean(str(after.target_name));
      if (referenceName) detail = `References ${referenceName}`;
      break;
    }
    case 'RESOURCE_REFERENCE_REMOVE': {
      const otherId = str(before.from_id) === entityId ? str(before.to_id) : str(before.from_id);
      const referenceName = lookups.names.get(otherId);
      if (referenceName) detail = `Reference to ${referenceName} removed`;
      break;
    }
    case 'RESOURCE_ATTRIBUTE_RESET': {
      const attribute = clean(str(after.attribute || before.attribute));
      if (attribute) detail = `${attribute} now uses its inherited value`;
      break;
    }
    case 'RESOURCE_CLONE': {
      const sourceName = lookups.names.get(str(after.source_id || before.source_id));
      if (sourceName) detail = `Copied from ${sourceName}`;
      break;
    }
    case 'RESOURCE_ARCHIVE': {
      const affected = Number(after.affected_signals || 0);
      detail = affected > 0 ? `${plural(affected, 'signal', 'signals')} stopped collecting` : undefined;
      break;
    }
    case 'RESOURCE_RESTORE': {
      const restored = Number(after.restored_signals || 0);
      detail = restored > 0 ? `${plural(restored, 'signal', 'signals')} collecting again` : undefined;
      break;
    }
    case 'SIGNAL_BULK': {
      const created = countOf(after.created);
      if (created > 0) action = `added ${plural(created, 'signal', 'signals')} to ${target || 'a resource'}`;
      break;
    }
    case 'SIGNAL_UPDATE': {
      const parts: string[] = [];
      if (before.display_name && after.display_name && before.display_name !== after.display_name) {
        parts.push(`renamed from "${str(before.display_name)}"`);
      }
      if (after.enabled === false) parts.push('collection paused');
      if (after.enabled === true) parts.push('collection resumed');
      if (after.connection_id) {
        const connName = lookups.names.get(str(after.connection_id));
        parts.push(connName ? `now read from ${connName}` : 'moved to another connection');
      }
      const handled = ['display_name', 'enabled', 'connection_id'];
      const rest = changeSummary(without(before, handled), without(after, handled));
      if (rest) parts.push(rest);
      detail = parts.length ? parts.join(' · ') : undefined;
      break;
    }
    case 'CONNECTION_UPDATE':
      detail = changeSummary(before, after);
      break;
    case 'OUTPUT_GROUP_UPDATE':
    case 'MODEL_TEMPLATE_UPDATE':
      detail = changeSummary(without(before, ['resource_id']), without(after, ['resource_id', 'members']), 'display_name');
      break;
    case 'CONNECTION_CREATE':
    case 'CAPTURE_REQUEST':
    case 'COMMISSION_REQUEST':
      if (after.protocol) detail = protocolLabel(str(after.protocol));
      break;
    case 'CONNECTION_DEGRADED':
      detail = str(after.last_error) || undefined;
      break;
    case 'COMMISSION_FAILED':
      detail = str(after.error_code) === 'TIMEOUT' ? 'The collector did not answer in time.' : str(after.error_code) || undefined;
      break;
    case 'OUTPUT_GROUP_DUPLICATE': {
      const resourceName = lookups.names.get(str(after.resource_id));
      if (!knownName && after.key) action = `${spec.verb} ${clean(str(after.key))}`;
      detail = resourceName ? `on ${resourceName}` : undefined;
      break;
    }
    case 'OUTPUT_GROUP_DRAFT': {
      const members = countOf(after.members);
      detail = members > 0 ? plural(members, 'field', 'fields') : undefined;
      break;
    }
    case 'EDGE_RENAME':
      if (before.name) detail = `previously ${clean(str(before.name))}`;
      break;
    case 'CONFIG_PUBLISH':
      if (after.desired) detail = `revision ${str(after.desired)}`;
      break;
    default:
      break;
  }
  return { actor, action, detail, tone };
}
