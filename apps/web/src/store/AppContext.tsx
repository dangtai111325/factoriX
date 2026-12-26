import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api/client'
import { useInstallation } from '../features/installation'
import {
  ActivityEvent,
  ConnectionDisplayState,
  ConnectionItem,
  DiagnosticItem,
  EdgeItem,
  EdgeSignalState,
  DataModelSummary,
  LayoutMachineNode,
  PlantScope,
  ResourceNode,
  SignalItem,
  TestExecutionState,
  TestStepResult,
} from '../types'
import {
  HealthMsg,
  LatestMsg,
  getPushedSignalIds,
  onStreamResync,
  onPushCoverageChange,
  subscribeHealth,
  subscribeSignals,
  useStreamStatus,
} from '../lib/liveStream'
import { CommissionResult, runConnectionTest } from '../lib/commissioning'
import { displayFreshness, normalizeQuality, serverStaleAfterMs } from '../lib/format'
import { endpointWithScheme, isNewProtocol, protocolFromApi, storedProtocol } from '../lib/protocols'
import { addressSummary as structuredSummary } from '../pages/06_AddDataWizard/address-editors/addressModel'
import { connectivityDelay, onConnectivityRestored, reportApiSuccess, useConnectivity } from '../lib/connectivity'
import { useCatalogSync } from '../lib/catalogSync'

const EMPTY_PLANT: PlantScope = {
  id: '',
  name: 'No site yet',
  code: '—',
  zone: 'Define the asset hierarchy first',
  status: 'maintenance',
  assetsCount: 0,
}

/** Resource type keys that act as a site scope (``plant`` only exists on older installations). */
const ALL_FACTORIES: PlantScope = { id: '', name: 'All factories', code: '—', zone: '', status: 'operational', assetsCount: 0 }

const SITE_TYPE_KEYS = new Set(['site', 'plant'])
/** Page size of the list endpoints (``/signals`` caps one page at 1000). */
const RESOURCE_PAGE_SIZE = 200
const CONNECTION_PAGE_SIZE = 500
const SIGNAL_PAGE_SIZE = 500
/** Parallel requests used when a signals page comes back full (legacy endpoint without cursor). */
const SIGNAL_BACKFILL_CONCURRENCY = 8

/** Server cap for one `/observations/latest` request; smaller chunks stay well below proxy URL limits. */
const LATEST_CHUNK = 100
/** Metadata (lists) refresh period while the push stream is open / closed. */
const META_REFRESH_OPEN_MS = 30000
const META_REFRESH_CLOSED_MS = 10000
/** Latest-value polling period for signals that are not pushed. */
const POLL_STREAM_DOWN_MS = 1500
const POLL_PARTIAL_MS = 2000
/** Coalescing window for applying live updates to React state. */
const LIVE_FLUSH_MS = 80

export interface AcquisitionField {
  name: string
  address: string
  dataType: string
  unit: string
}

export interface AcquisitionDraft {
  protocol: 'modbus' | 'opcua' | 'mqtt' | 'http'
  name: string
  host: string
  port: string
  /** Modbus unit id, MQTT topic filter, or HTTP path depending on protocol */
  extra: string
  intervalMs: number
  resourceId: string
  fields: AcquisitionField[]
  mqttQos?: number
  mqttClientId?: string
  mqttVersion?: string
  mqttKeepalive?: number
  mqttTls?: boolean
  mqttAnonymous?: boolean
  httpMethod?: string
}

interface PreparedConnection {
  connectionId: string
  jobId: string
  edgeId: string
}

/** Status of the shared metadata load (resources, connections, signals, edges). */
export type LoadState = 'loading' | 'ready' | 'error'

interface AppContextType {
  /**
   * 'loading' until the first successful load; 'error' when no load has succeeded yet (pages must show
   * an error with Retry, never an empty state); 'ready' once data was loaded at least once. A later
   * background failure keeps 'ready' (data stays visible) and only sets `loadError`.
   */
  loadState: LoadState
  /** True once the first latest-values read finished (R2-18: counts are not shown before that). */
  latestValuesLoaded: boolean
  loadError: string | null
  /** Re-run the metadata load (Retry button). */
  retryLoad: () => Promise<void>
  refresh: () => Promise<void>
  isDemoMode: boolean
  demoScenario: 'healthy'
  setDemoScenario: (value: import('../types').DemoScenario) => void
  availablePlants: PlantScope[]
  currentPlant: PlantScope
  setCurrentPlant: (plant: PlantScope) => void
  resources: ResourceNode[]
  connections: ConnectionItem[]
  edges: EdgeItem[]
  signals: SignalItem[]
  /** Quality/freshness only, across all authorized signals already loaded by this provider. */
  installationSignalStates: EdgeSignalState[]
  layoutNodes: LayoutMachineNode[]
  /** Data models (GET /api/v1/data-models), for counts and search. */
  dataModels: DataModelSummary[]
  activities: ActivityEvent[]
  diagnostics: DiagnosticItem[]
  scopedResources: ResourceNode[]
  scopedConnections: ConnectionItem[]
  scopedSignals: SignalItem[]
  selectedResourceId: string
  setSelectedResourceId: (id: string) => void
  selectedConnectionId: string
  setSelectedConnectionId: (id: string) => void
  selectedSignalId: string
  setSelectedSignalId: (id: string) => void
  isStreaming: boolean
  setIsStreaming: (streaming: boolean) => void
  searchOpen: boolean
  setSearchOpen: (open: boolean) => void
  searchQuery: string
  setSearchQuery: (query: string) => void
  collectorLabel: string
  resetToReference: () => void
  addResource: (resource: Partial<ResourceNode>, siteOptions?: { site_id?: string; create_site_timezone?: string }) => Promise<{ edgeCreated?: boolean; edgeId?: string; edgeName?: string }>
  moveResource: (resourceId: string, newParentId: string) => Promise<{ success: boolean; error?: string }>
  archiveResource: (resourceId: string) => Promise<{ success: boolean; error?: string }>
  updateLayoutNode: (id: string, updates: Partial<LayoutMachineNode>) => void
  /** Real connectivity test (REACH + AUTH) run by the Edge collector. */
  testConnection: (id: string) => Promise<{ success: boolean; latency: number; result: CommissionResult }>
  runDeterministicConnectionTest: (id: string, scenario?: string) => Promise<{ overallStatus: TestExecutionState; latency: number; steps: TestStepResult[] }>
  prepareAcquisition: (draft: AcquisitionDraft) => Promise<PreparedConnection>
  commissionAcquisition: (connectionId: string) => Promise<{ passed: boolean; stages: Array<{ name: string; status: string; latency?: number }>; errorCode?: string }>
  activateAcquisition: (prepared: PreparedConnection, draft: AcquisitionDraft) => Promise<void>
  deleteConnection: (connectionId: string) => Promise<void>
  addSignal: (signal: Partial<SignalItem>) => void
  bulkDeleteSignals: (signalIds: string[]) => { count: number; undo: () => void }
  saveCalculatedSignal: (signal: Partial<SignalItem>) => void
}

const AppContext = createContext<AppContextType | undefined>(undefined)

function text(value: unknown): string {
  return value == null ? '' : String(value)
}

function codeFrom(name: string): string {
  const raw = name
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .replace(/[^A-Za-z0-9._-]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64)
  if (!raw) return `R${Date.now().toString(36)}`.slice(0, 64)
  return /^[A-Za-z0-9]/.test(raw) ? raw : `R-${raw}`.slice(0, 64)
}

export const protocolOf = protocolFromApi

function signalType(value: string): SignalItem['dataType'] {
  const name = value.toLowerCase()
  if (name.includes('bool')) return 'boolean'
  if (name.includes('int')) return 'integer'
  if (name.includes('string')) return 'string'
  return 'analog'
}

function descendants(all: ResourceNode[], rootId: string): Set<string> {
  const children = new Map<string, string[]>()
  all.forEach((item) => {
    if (!item.parentId) return
    const list = children.get(item.parentId) || []
    list.push(item.id)
    children.set(item.parentId, list)
  })
  const keep = new Set<string>()
  const walk = (id: string) => {
    keep.add(id)
    ;(children.get(id) || []).forEach(walk)
  }
  walk(rootId)
  return keep
}

export function scopeToPlant(all: ResourceNode[], plantId: string): ResourceNode[] {
  if (!plantId) return all
  const byId = new Map(all.map((item) => [item.id, item]))
  const keep = descendants(all, plantId)
  let cursor = byId.get(plantId)
  while (cursor?.parentId) {
    keep.add(cursor.parentId)
    cursor = byId.get(cursor.parentId)
  }
  return all.filter((item) => {
    if (keep.has(item.id)) return true
    const site = nearestSiteOf(all, item.id, byId)
    return !site || site.id === plantId
  })
}

/** Nearest ancestor (or the resource itself) that scopes a site: no ``plant`` type is required. */
function nearestSiteOf(all: ResourceNode[], id: string, byId = new Map(all.map((item) => [item.id, item]))): ResourceNode | undefined {
  if (!id) return undefined
  let cursor = byId.get(id)
  const seen = new Set<string>()
  while (cursor && !seen.has(cursor.id)) {
    if (SITE_TYPE_KEYS.has(cursor.type)) return cursor
    seen.add(cursor.id)
    cursor = cursor.parentId ? byId.get(cursor.parentId) : undefined
  }
  return undefined
}

type ListPage = { items?: Array<Record<string, unknown>>; next_cursor?: string | null }

/** Every page of ``/api/v1/resources?view=all``: cursor pagination until ``next_cursor`` is empty. */
async function fetchEveryResource(): Promise<Array<Record<string, unknown>>> {
  const rows: Array<Record<string, unknown>> = []
  const seen = new Set<string>()
  let cursor = ''
  for (let page = 0; page < 500; page += 1) {
    const query = new URLSearchParams({ view: 'all', limit: String(RESOURCE_PAGE_SIZE) })
    if (cursor) query.set('cursor', cursor)
    const result = await api<ListPage>(`/api/v1/resources?${query.toString()}`)
    for (const row of result.items || []) {
      const id = text(row.id)
      if (!id || seen.has(id)) continue
      seen.add(id)
      rows.push(row)
    }
    const next = text(result.next_cursor)
    if (!next || next === cursor) break
    cursor = next
  }
  return rows
}

/**
 * Every signal (local Center + mirrored Edge), following cursor pagination when the server
 * provides it. A legacy server without cursor metadata is backfilled per resource when the
 * first page fills up, preserving old installations.
 */
async function fetchEverySignal(resourceIds: string[]): Promise<Array<Record<string, unknown>>> {
  const rows: Array<Record<string, unknown>> = []
  const seen = new Set<string>()
  const push = (items: Array<Record<string, unknown>>) => {
    for (const row of items) {
      const id = text(row.id)
      if (!id || seen.has(id)) continue
      seen.add(id)
      rows.push(row)
    }
  }
  let cursor = ''
  let needsLegacyBackfill = false
  for (let page = 0; page < 500; page += 1) {
    const query = new URLSearchParams({ limit: String(SIGNAL_PAGE_SIZE) })
    if (cursor) query.set('cursor', cursor)
    const result = await api<ListPage>(`/api/v1/signals?${query.toString()}`)
    const items = result.items || []
    push(items)
    const hasCursorContract = 'next_cursor' in result || 'total' in result
    const next = text(result.next_cursor)
    if (next && next !== cursor) {
      cursor = next
      continue
    }
    if (hasCursorContract) break
    if (items.length < SIGNAL_PAGE_SIZE) break
    needsLegacyBackfill = true
    break
  }
  if (!needsLegacyBackfill) return rows
  for (let index = 0; index < resourceIds.length; index += SIGNAL_BACKFILL_CONCURRENCY) {
    const chunk = resourceIds.slice(index, index + SIGNAL_BACKFILL_CONCURRENCY)
    const pages = await Promise.all(
      chunk.map((resourceId) =>
        api<ListPage>(`/api/v1/signals?resource_id=${encodeURIComponent(resourceId)}&limit=${SIGNAL_PAGE_SIZE}`).catch(
          (error) => {
            console.warn('Signals of a resource could not be loaded', error)
            return { items: [] } as ListPage
          },
        ),
      ),
    )
    pages.forEach((page) => push(page.items || []))
  }
  return rows
}

/** Every connection (local Center + readable mirrored Edge), following cursor pagination. */
async function fetchEveryConnection(): Promise<Array<Record<string, unknown>>> {
  const rows: Array<Record<string, unknown>> = []
  const seen = new Set<string>()
  let cursor = ''
  for (let page = 0; page < 500; page += 1) {
    const query = new URLSearchParams({ limit: String(CONNECTION_PAGE_SIZE) })
    if (cursor) query.set('cursor', cursor)
    const result = await api<ListPage>(`/api/v1/connections?${query.toString()}`)
    for (const row of result.items || []) {
      const id = text(row.id)
      if (!id || seen.has(id)) continue
      seen.add(id)
      rows.push(row)
    }
    const next = text(result.next_cursor)
    if (!next || next === cursor) break
    cursor = next
  }
  return rows
}

/** Derive the connection display state from lifecycle status and the server-computed effective health. */
export function connectionDisplayState(input: {
  lifecycleStatus?: string
  effectiveHealth?: string
  health?: string
  signalsCount?: number
  mirrored?: boolean
}): ConnectionDisplayState {
  const lifecycle = text(input.lifecycleStatus).toUpperCase()
  if (lifecycle === 'PAUSED') return 'paused'
  const eff = text(input.effectiveHealth || input.health).toUpperCase()
  if (eff === 'PAUSED') return 'paused'
  // Mirrored connections may predate signal->connection catalog relations: an unknown 0 count
  // must not downgrade an otherwise healthy Edge connection to "idle".
  if (eff === 'IDLE' || (!input.mirrored && (input.signalsCount ?? 0) === 0)) return 'idle'
  if (eff === 'HEALTHY' || eff === 'ONLINE' || eff === 'UP' || eff === 'RATE_LIMITED') return 'connected'
  if (eff === 'DEGRADED' || eff === 'OFFLINE' || eff === 'DOWN' || eff === 'AUTH_FAILED' || eff === 'ERROR') return 'degraded'
  return 'unknown'
}

function addressSummary(kind: string, address: Record<string, unknown> | undefined): string {
  if (!address) return ''
  if (isNewProtocol(kind)) return structuredSummary(kind, address)
  if (kind.startsWith('modbus') || address.offset !== undefined) {
    const unit = address.unit_id !== undefined ? `unit ${text(address.unit_id)} · ` : ''
    return `${unit}${text(address.register_area || 'holding')} ${text(address.offset)} (${text(address.native_type || 'uint16')})`
  }
  if (address.node_id) return text(address.node_id)
  const parts = [address.topic, address.path, address.jsonpath].map(text).filter(Boolean)
  return parts.join(' · ')
}

function mapConnection(row: Record<string, unknown>): ConnectionItem {
  const signalsCount = Number(row.signal_count ?? row.signals_count ?? 0) || 0
  const lifecycleStatus = text(row.status).toUpperCase()
  const health = text(row.health).toUpperCase()
  const effectiveHealth = text(row.effective_health || row.health).toUpperCase()
  const config = (row.config_json as Record<string, unknown>) || (row.config as Record<string, unknown>) || {}
  const protocol = protocolOf(text(row.protocol))
  const mirrored = Boolean(row.mirrored)
  const readOnly = Boolean(row.read_only || mirrored)
  const originInstallationId = text(row.origin_installation_id) || undefined
  const fleetInstallationId = text(row.fleet_installation_id) || undefined
  return {
    id: text(row.id),
    name: text(row.name),
    protocol,
    endpoint: endpointWithScheme(protocol, text(row.endpoint_redacted || row.endpoint)),
    status: connectionDisplayState({ lifecycleStatus, effectiveHealth, health, signalsCount, mirrored }),
    lifecycleStatus,
    health,
    effectiveHealth,
    version: Number(row.version || 1),
    lastError: text(row.last_error),
    plantId: text(row.site_id),
    siteId: text(row.site_id),
    edgeId: text(row.edge_id || row.fleet_installation_id || row.origin_installation_id),
    edgeName: text(row.edge_name || row.origin_label) || undefined,
    readOnly,
    mirrored,
    ownerKind: text(row.owner_kind) || undefined,
    originKind: text(row.origin_kind) || undefined,
    originId: text(row.origin_id) || undefined,
    fleetInstallationId,
    originLabel: text(row.origin_label) || undefined,
    originInstallationId,
    linkStatus: text(row.link_status) || undefined,
    latencyMs: 0,
    lastConnected: text(row.last_success_at),
    lastSuccessAt: text(row.last_success_at),
    signalsCount,
    messagesPerMin: Number(row.messages_per_min ?? 0) || 0,
    throughputPerSec: (Number(row.messages_per_min ?? 0) || 0) / 60,
    errorRate: 0,
    secretConfigured: Boolean(row.secret_configured),
    config,
  }
}

interface LiveState {
  traceEvent?: string
  value: unknown
  quality: string
  reasonCode: string
  receivedTime: string
  sourceTime: string
  lastAcquiredAt?: string
  lastValueChangedAt?: string
  evaluatedAt?: string
  staleAfterMs?: number
  dataEpoch?: number
  sourceHealth?: string
  connectionHealth?: string
  brokerHealth?: string
  storageHealth?: string
  /** Server verdict: FRESH | DELAYED | STALE (DELAYED = current at the source, late in the pipeline). */
  freshness?: string
  deliveryLagMs?: number
}

/** Push and polling both missing for this long beyond the threshold: the client marks the value stale. */
const CLIENT_SAFETY_MARGIN_MS = 15000

function timeOf(iso: string): number {
  if (!iso) return 0
  const ts = Date.parse(iso)
  return Number.isNaN(ts) ? 0 : ts
}

function optNumber(value: unknown): number | undefined {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim()) {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return undefined
}

function liveFromRow(row: Record<string, unknown>): LiveState {
  const value = row.value !== undefined ? row.value : (row.value_json as { v?: unknown } | undefined)?.v
  const receivedTime = text(row.last_acquired_at || row.received_time || row.event_time)
  return {
    value: value === undefined ? null : value,
    quality: normalizeQuality(row.effective_status ?? row.quality),
    reasonCode: text(row.reason_code),
    receivedTime,
    sourceTime: text(row.source_time),
    lastAcquiredAt: text(row.last_acquired_at || row.received_time || row.event_time) || undefined,
    lastValueChangedAt: text(row.last_value_changed_at) || undefined,
    evaluatedAt: text(row.evaluated_at) || undefined,
    staleAfterMs: optNumber(row.stale_after_ms),
    dataEpoch: optNumber(row.data_epoch),
    sourceHealth: text(row.source_health) || undefined,
    connectionHealth: text(row.connection_health) || undefined,
    brokerHealth: text(row.broker_health) || undefined,
    storageHealth: text(row.storage_health) || undefined,
    freshness: text(row.freshness) || undefined,
    deliveryLagMs: optNumber(row.delivery_lag_ms),
  }
}

interface SignalMeta extends SignalItem {
  enabled: boolean
}

function mapSignal(row: Record<string, unknown>, connectionName: Map<string, string>, listIndex = 0): SignalMeta {
  const dataType = text(row.data_type)
  const addressJson = (row.address_json as Record<string, unknown>) || undefined
  const addressKind = text(row.address_kind)
  const source = (row.source as Record<string, unknown> | undefined) || undefined
  const connectionId = text(row.connection_id || source?.connection_id)
  const summary = addressSummary(addressKind, addressJson)
  const mirrored = Boolean(row.mirrored)
  const readOnly = Boolean(row.read_only || mirrored)
  return {
    id: text(row.id),
    key: text(row.key),
    name: text(row.key),
    displayName: text(row.display_name || row.key),
    tag: text(row.key),
    data_type: dataType,
    connectionId,
    sourceConnectionId: connectionId,
    sourceConnectionName:
      text(row.connection_name || source?.connection_name) || connectionName.get(connectionId) || '',
    connectionProtocol: text(row.connection_protocol || source?.protocol),
    edgeName: text(row.edge_name || source?.edge_name || row.origin_label) || undefined,
    readOnly,
    mirrored,
    ownerKind: text(row.owner_kind) || undefined,
    originKind: text(row.origin_kind) || undefined,
    originId: text(row.origin_id) || undefined,
    fleetInstallationId: text(row.fleet_installation_id) || undefined,
    originLabel: text(row.origin_label) || undefined,
    originInstallationId: text(row.origin_installation_id) || undefined,
    linkStatus: text(row.link_status) || undefined,
    resourceId: text(row.resource_id),
    resourcePath: text(row.resource_name || row.resource_code),
    dataType: dataType === 'boolean' || dataType === 'bool' ? 'boolean' : signalType(dataType),
    unit: text(row.unit),
    enabled: row.enabled !== false,
    version: Number(row.version || 1),
    addressKind,
    addressJson,
    sourceOrdinal: Number(row.source_ordinal ?? 0) || 0,
    listIndex,
    bindingAddress: summary || undefined,
    topic: text(addressJson?.topic || addressJson?.path || addressJson?.node_id) || undefined,
    address: addressJson?.jsonpath ? text(addressJson.jsonpath) : summary || undefined,
    expectedIntervalMs: row.expected_interval_ms != null ? Number(row.expected_interval_ms) : undefined,
    rawInherit: row.raw_inherit === undefined || row.raw_inherit === null ? undefined : Boolean(row.raw_inherit),
    rawPolicyChangedAt: text(row.raw_policy_changed_at) || undefined,
    staleAfterMs: optNumber(row.stale_after_ms),
    sampleIntervalMs: Number(row.expected_interval_ms || 1000),
    currentValue: '—',
    value: null,
    quality: 'NO_DATA',
    lastUpdated: '',
  }
}

export const AppProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { profile } = useInstallation()
  const isCenter = profile?.role === 'CENTER'
  const explicitPlant = useRef(false)
  const [allResources, setAllResources] = useState<ResourceNode[]>([])
  const [connections, setConnections] = useState<ConnectionItem[]>([])
  const [edges, setEdges] = useState<EdgeItem[]>([])
  const [signalMeta, setSignalMeta] = useState<SignalMeta[]>([])
  const [layoutNodes, setLayoutNodes] = useState<LayoutMachineNode[]>([])
  const [dataModels, setDataModels] = useState<DataModelSummary[]>([])
  const [activities, setActivities] = useState<ActivityEvent[]>([])
  const [diagnostics, setDiagnostics] = useState<DiagnosticItem[]>([])
  const [plants, setPlants] = useState<PlantScope[]>([])
  const [currentPlant, assignCurrentPlant] = useState<PlantScope>(EMPTY_PLANT)
  const setCurrentPlant = (plant: PlantScope) => { explicitPlant.current = true; assignCurrentPlant(plant) }
  const [selectedResourceId, setSelectedResourceId] = useState('')
  const [selectedConnectionId, setSelectedConnectionId] = useState('')
  const [selectedSignalId, setSelectedSignalId] = useState('')
  const [isStreaming, setIsStreaming] = useState(true)
  const [searchOpen, setSearchOpen] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [collectorLabel, setCollectorLabel] = useState('Collector: not enrolled')
  const [loadState, setLoadState] = useState<LoadState>('loading')
  const [latestValuesLoaded, setLatestValuesLoaded] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const loadedOnceRef = useRef(false)
  const streamStatus = useStreamStatus()
  // R3-OV-01: while the appliance cannot be reached nothing on screen is current. Statuses read
  // "Unknown (no connection to appliance)" instead of the last value or a client-side Stale.
  const { lost: connectivityLost } = useConnectivity()

  // Live values live outside the metadata so a metadata refresh never wipes them.
  const liveRef = useRef<Map<string, LiveState>>(new Map())
  const serverOffsetMsRef = useRef(0)
  const [liveTick, setLiveTick] = useState(0)
  // Re-evaluates client-side staleness between server reconciliations.
  const [clockTick, setClockTick] = useState(0)
  const flushTimer = useRef<number | null>(null)
  const signalIdsRef = useRef<string[]>([])
  const metaSeqRef = useRef(0)
  const metaAppliedRef = useRef(0)
  // Latest selected resource, read by the metadata load without re-creating it on every selection.
  const selectedResourceRef = useRef('')
  selectedResourceRef.current = selectedResourceId

  const scheduleLiveFlush = useCallback(() => {
    if (flushTimer.current !== null) return
    flushTimer.current = window.setTimeout(() => {
      flushTimer.current = null
      setLiveTick((tick) => tick + 1)
    }, LIVE_FLUSH_MS)
  }, [])

  useEffect(() => () => {
    if (flushTimer.current !== null) window.clearTimeout(flushTimer.current)
  }, [])

  useEffect(() => {
    const timer = window.setInterval(() => setClockTick((tick) => tick + 1), 5000)
    return () => window.clearInterval(timer)
  }, [])

  /** Merge one live state; older epoch or older acquisition never overwrites newer state. */
  const applyLive = useCallback((signalId: string, next: LiveState, changedDuringRead = false): boolean => {
    const current = liveRef.current.get(signalId)
    let unchanged = false
    if (current) {
      const curEpoch = current.dataEpoch ?? 1
      const nextEpoch = next.dataEpoch ?? curEpoch
      if (next.dataEpoch !== undefined && nextEpoch < curEpoch) return false
      const curTs = timeOf(current.lastAcquiredAt || current.receivedTime)
      const nextTs = timeOf(next.lastAcquiredAt || next.receivedTime)
      if (nextEpoch === curEpoch && curTs && nextTs && nextTs < curTs) return false
      if (changedDuringRead && nextEpoch === curEpoch && (!curTs || nextTs <= curTs)) return false
      unchanged =
        nextEpoch === curEpoch &&
        curTs === nextTs &&
        current.value === next.value &&
        current.quality === next.quality &&
        current.sourceTime === next.sourceTime &&
        current.reasonCode === next.reasonCode &&
        current.lastValueChangedAt === next.lastValueChangedAt &&
        current.sourceHealth === next.sourceHealth &&
        current.connectionHealth === next.connectionHealth &&
        current.brokerHealth === next.brokerHealth &&
        current.storageHealth === next.storageHealth &&
        current.staleAfterMs === next.staleAfterMs &&
        current.freshness === next.freshness &&
        current.traceEvent === next.traceEvent
    }
    if (next.evaluatedAt) {
      const serverTs = timeOf(next.evaluatedAt)
      if (serverTs > 0) serverOffsetMsRef.current = serverTs - Date.now()
    }
    if (unchanged) return false
    liveRef.current.set(signalId, next)
    return true
  }, [])

  const fetchLatest = useCallback(async (ids: string[]) => {
    const unique = Array.from(new Set(ids.filter(Boolean)))
    if (!unique.length) return
    const before = new Map(unique.map((id) => [id, liveRef.current.get(id)]))
    const chunks: string[][] = []
    for (let i = 0; i < unique.length; i += LATEST_CHUNK) chunks.push(unique.slice(i, i + LATEST_CHUNK))
    const pages = await Promise.all(
      chunks.map((chunk) =>
        api<{ items: Array<Record<string, unknown>> }>(`/api/v1/observations/latest?signal_ids=${chunk.join(',')}`).catch((error) => {
          console.warn('Latest values request failed', error)
          return { items: [] as Array<Record<string, unknown>> }
        }),
      ),
    )
    let changed = false
    for (const page of pages) {
      for (const row of page.items || []) {
        const id = text(row.signal_id)
        if (!before.has(id)) continue
        if (applyLive(id, liveFromRow(row), before.get(id) !== liveRef.current.get(id))) changed = true
      }
    }
    if (changed) scheduleLiveFlush()
    setLatestValuesLoaded(true)
  }, [applyLive, scheduleLiveFlush])

  const resources = useMemo(
    () => scopeToPlant(allResources, currentPlant.id),
    [allResources, currentPlant.id],
  )
  const resourceIds = useMemo(() => new Set(resources.map((item) => item.id)), [resources])
  const scopedConnections = useMemo(() => {
    const plant = currentPlant.id ? allResources.find((item) => item.id === currentPlant.id) : undefined
    const siteId = plant?.attributes?.siteId
    const scoped = siteId ? connections.filter((item) => !item.plantId || item.plantId === siteId) : connections
    if (!connectivityLost) return scoped
    return scoped.map((item) => ({ ...item, status: 'unknown', noConnection: true }))
  }, [allResources, connections, currentPlant.id, connectivityLost])

  // Ids the server currently pushes (socket open + heartbeat-verified); their verdicts are current.
  const [pushedIds, setPushedIds] = useState<Set<string>>(() => getPushedSignalIds())
  useEffect(() => onPushCoverageChange(() => setPushedIds(getPushedSignalIds())), [])

  const signals = useMemo<SignalItem[]>(() => {
    void liveTick
    void clockTick
    const now = Date.now()
    // R3-CN-02: signals of a paused connection read "Paused" (neutral), not Stale, on every page.
    const pausedConnections = new Set(
      connections.filter((conn) => conn.lifecycleStatus === 'PAUSED').map((conn) => conn.id),
    )
    return signalMeta.map((meta) => {
      const live = liveRef.current.get(meta.id)
      if (connectivityLost && meta.enabled) {
        // Last known value stays visible, but its status is unknown: never a client-side Stale.
        return {
          ...meta,
          value: live?.value == null ? null : (live.value as SignalItem['value']),
          currentValue: live?.value == null ? '—' : (live.value as SignalItem['currentValue']),
          linkStatus: meta.originInstallationId ? 'UNKNOWN' : meta.linkStatus,
          quality: 'NO_CONNECTION',
          reasonCode: 'NO_CONNECTION',
          qualityReason: 'NO_CONNECTION',
          lastUpdated: live?.receivedTime || '',
          receivedTime: live?.receivedTime || '',
          sourceTime: live?.sourceTime || '',
        }
      }
      if (!meta.enabled) {
        return {
          ...meta,
          quality: 'DISABLED',
          value: live?.value === undefined ? null : (live.value as SignalItem['value']),
          currentValue: live?.value == null ? '—' : (live.value as SignalItem['currentValue']),
          lastUpdated: live?.receivedTime || '',
          receivedTime: live?.receivedTime || '',
          sourceTime: live?.sourceTime || '',
        }
      }
      if (meta.enabled && meta.connectionId && pausedConnections.has(meta.connectionId)) {
        return {
          ...meta,
          value: live?.value == null ? null : (live.value as SignalItem['value']),
          currentValue: live?.value == null ? '—' : (live.value as SignalItem['currentValue']),
          quality: 'PAUSED',
          reasonCode: 'CONNECTION_PAUSED',
          qualityReason: 'CONNECTION_PAUSED',
          lastUpdated: live?.receivedTime || '',
          receivedTime: live?.receivedTime || '',
          sourceTime: live?.sourceTime || '',
        }
      }
      if (!live) return meta
      const value = live.value as SignalItem['value']
      // The server is the single evaluator of freshness (FRESH / DELAYED / STALE): it pushes every
      // transition for subscribed signals and the REST poll returns a fresh verdict. The browser does
      // NOT flip GOOD to STALE by its own clock any more (that turned every pipeline delay into
      // "Stale" and blanked the value). Safety net only: when neither push nor polling produced a
      // verdict for threshold + 15 s, the value is marked stale.
      const staleAfter = serverStaleAfterMs(live.staleAfterMs, meta.staleAfterMs)
      const acquiredTime = live.lastAcquiredAt || live.receivedTime
      const approxNow = now + serverOffsetMsRef.current
      const evaluatedTs = timeOf(live.evaluatedAt || '') || timeOf(acquiredTime)
      const pushedLive = pushedIds.has(meta.id)
      const verdictExpired = !pushedLive && evaluatedTs > 0 && approxNow - evaluatedTs > staleAfter + CLIENT_SAFETY_MARGIN_MS
      const becameStale = live.quality === 'GOOD' && verdictExpired
      const quality = becameStale ? 'STALE' : live.quality
      const freshness = becameStale ? 'STALE' : displayFreshness(live.freshness, live.quality, acquiredTime, staleAfter)
      const reasonCode = becameStale ? 'NO_FRESH_ACQUISITION' : live.reasonCode || undefined
      return {
        ...meta,
        value: value == null ? null : value,
        currentValue: value == null ? '—' : value,
        quality,
        reasonCode,
        qualityReason: reasonCode,
        lastUpdated: acquiredTime,
        receivedTime: live.receivedTime || acquiredTime,
        lastAcquiredAt: acquiredTime || undefined,
        lastValueChangedAt: live.lastValueChangedAt,
        sourceTime: live.sourceTime,
        evaluatedAt: live.evaluatedAt,
        staleAfterMs: staleAfter,
        dataEpoch: live.dataEpoch,
        traceEvent: live.traceEvent,
        sourceHealth: becameStale ? 'STALE' : live.sourceHealth,
        connectionHealth: live.connectionHealth,
        brokerHealth: live.brokerHealth,
        storageHealth: live.storageHealth,
        freshness,
        deliveryLagMs: freshness === 'DELAYED' ? live.deliveryLagMs : undefined,
      }
    })
  }, [signalMeta, liveTick, clockTick, connectivityLost, connections, pushedIds])

  const scopedSignals = useMemo(
    () => signals.filter((item) => !currentPlant.id || resourceIds.has(item.resourceId)),
    [signals, currentPlant.id, resourceIds],
  )
  const installationSignalStates = useMemo(
    () => signals.map(({ id, quality, freshness, originInstallationId, originLabel, linkStatus, lastAcquiredAt, receivedTime }) =>
      ({ id, quality, freshness, originInstallationId, originLabel, linkStatus, lastAcquiredAt, receivedTime })),
    [signals],
  )

  const loadMetadata = useCallback(async () => {
    // U2: ordering guard. A refresh that started earlier but resolves later must not put old lists back.
    const seq = ++metaSeqRef.current
    type Page = { items: Array<Record<string, unknown>> }
    // Secondary lists must not block the core load: on failure they keep their previous content.
    const optional = (path: string) =>
      api<Page>(path).catch((error) => {
        console.warn(`Optional list ${path} could not be loaded`, error)
        return null
      })
    // Resources first (signals are read per resource when the signal page is truncated), then the
    // rest in parallel. Nothing is capped at one page any more.
    const resourceRows = await fetchEveryResource()
    const signalResourceIds = resourceRows.map((row) => text(row.id)).filter(Boolean)
    const [connectionRows, signalRows, modelList, auditPage, edgePage] = await Promise.all([
      fetchEveryConnection(),
      fetchEverySignal(signalResourceIds),
      optional('/api/v1/data-models'),
      optional('/api/v1/audit-events?limit=50'),
      api<Page>('/api/v1/edges'),
    ])
    if (seq < metaAppliedRef.current) return
    metaAppliedRef.current = seq
    const mappedResources: ResourceNode[] = resourceRows.map((row) => {
      const pathCode = text(row.path_code)
      const readOnly = Boolean(row.read_only)
      const mirrored = Boolean(row.mirrored)
      const ownerKind = text(row.owner_kind)
      const originKind = text(row.origin_kind)
      const originId = text(row.origin_id)
      const originInstallationId = text(row.origin_installation_id)
      const originLabel = text(row.origin_label || row.edge_label)
      const fleetInstallationId = text(row.fleet_installation_id)
      const linkStatus = text(row.link_status)
      const mountId = text(row.mount_id)
      const mountAlias = text(row.mount_alias)
      const readonlyReason = text(row.readonly_reason)
      return {
        id: text(row.id),
        name: text(row.name),
        type: text(row.type_key) as ResourceNode['type'],
        code: text(row.code),
        status: 'idle',
        parentId: row.parent_id ? text(row.parent_id) : undefined,
        parent_id: row.parent_id ? text(row.parent_id) : undefined,
        pathCode: pathCode || undefined,
        path_code: pathCode || undefined,
        siteId: text(row.site_id) || undefined,
        site_id: text(row.site_id) || undefined,
        typeKey: text(row.type_key) || undefined,
        type_key: text(row.type_key) || undefined,
        description: text(row.description) || undefined,
        readOnly,
        read_only: readOnly,
        mirrored,
        ownerKind: ownerKind || undefined,
        owner_kind: ownerKind || undefined,
        originKind: originKind || undefined,
        origin_kind: originKind || undefined,
        originId: originId || undefined,
        origin_id: originId || undefined,
        originInstallationId: originInstallationId || undefined,
        origin_installation_id: originInstallationId || undefined,
        originLabel: originLabel || undefined,
        origin_label: originLabel || undefined,
        edgeLabel: text(row.edge_label) || undefined,
        edge_label: text(row.edge_label) || undefined,
        fleetInstallationId: fleetInstallationId || undefined,
        fleet_installation_id: fleetInstallationId || undefined,
        linkStatus: linkStatus || undefined,
        link_status: linkStatus || undefined,
        mountId: mountId || undefined,
        mount_id: mountId || undefined,
        mountAlias: mountAlias || null,
        mount_alias: mountAlias || null,
        isMountRoot: Boolean(row.is_mount_root),
        is_mount_root: Boolean(row.is_mount_root),
        readonlyReason: readonlyReason || undefined,
        readonly_reason: readonlyReason || undefined,
        attributes: {
          siteId: text(row.site_id),
          version: text(row.version || 1),
          site_id: text(row.site_id),
          path_code: pathCode,
          pathCode,
          type_key: text(row.type_key),
          typeKey: text(row.type_key),
          description: text(row.description),
          read_only: readOnly,
          readOnly,
          mirrored,
          owner_kind: ownerKind,
          ownerKind,
          origin_kind: originKind,
          originKind,
          origin_id: originId,
          originId,
          origin_installation_id: originInstallationId,
          originInstallationId,
          origin_label: originLabel,
          originLabel,
          fleet_installation_id: fleetInstallationId,
          fleetInstallationId,
          link_status: linkStatus,
          linkStatus,
          mount_id: mountId,
          mountId,
          mount_alias: mountAlias,
          mountAlias,
          is_mount_root: Boolean(row.is_mount_root),
          isMountRoot: Boolean(row.is_mount_root),
          readonly_reason: readonlyReason,
          readonlyReason,
        },
      }
    })
    // Site scopes: any resource typed site (or legacy plant). The current site stays selected; for a
    // fresh load it comes from the nearest site ancestor of the selected resource.
    const siteRows = mappedResources.filter((item) => SITE_TYPE_KEYS.has(item.type))
    const nextPlants = siteRows.map((item) => ({
      id: item.id,
      name: item.name,
      code: item.code,
      zone: mappedResources.find((parent) => parent.id === item.parentId)?.name || 'Enterprise',
      status: 'operational' as const,
      assetsCount: descendants(mappedResources, item.id).size,
    }))
    const center = isCenter || mappedResources.some(item => item.mirrored)
    const all = { ...ALL_FACTORIES, assetsCount: mappedResources.length }
    setPlants(center ? [all, ...nextPlants] : nextPlants)
    const selectedId = selectedResourceRef.current
    assignCurrentPlant((current) => {
      if (center && (!explicitPlant.current || !current.id)) return all
      const kept = nextPlants.find((item) => item.id === current.id)
      if (kept) return kept
      const ancestor = nearestSiteOf(mappedResources, selectedId)
      const scoped = ancestor ? nextPlants.find((item) => item.id === ancestor.id) : undefined
      return center ? all : scoped || nextPlants[0] || EMPTY_PLANT
    })
    setAllResources(mappedResources)

    const connectionName = new Map(connectionRows.map((row) => [text(row.id), text(row.name)]))
    setConnections(connectionRows.map(mapConnection))

    const metas = signalRows.map((row, index) => mapSignal(row, connectionName, index))
    const ids = metas.map((item) => item.id).filter(Boolean)
    signalIdsRef.current = ids
    // Forget live values of signals that no longer exist; keep everything else untouched.
    const keep = new Set(ids)
    for (const id of Array.from(liveRef.current.keys())) {
      if (!keep.has(id)) liveRef.current.delete(id)
    }
    setSignalMeta(metas)
    setLayoutNodes([])
    if (modelList) {
      // GET /data-models answers a plain array (tolerate a {items} page as well).
      const rows: Array<Record<string, unknown>> = Array.isArray(modelList) ? modelList : modelList.items || []
      setDataModels(
        rows.map((row) => ({
          id: text(row.id),
          name: text(row.name || row.display_name),
          description: text(row.description),
          state: text(row.state).toUpperCase() === 'PAUSED' ? 'PAUSED' : 'RUNNING',
          machines: Array.isArray(row.machines) ? row.machines.map(text) : [],
          machineIds: Array.isArray(row.machine_ids) ? row.machine_ids.map(text) : [],
          sampleMs: Number(row.sample_ms) || 1000,
          fieldCount: Number(row.field_count) || 0,
          errorCount: Number(row.error_count) || 0,
        })),
      )
    }
    if (auditPage) setActivities(
      (auditPage.items || []).map((row) => ({
        id: text(row.id),
        timestamp: text(row.occurred_at),
        severity: 'info',
        source: text(row.entity_type || 'Center'),
        eventType: text(row.event_type),
        message: `${text(row.event_type)} ${text(row.entity_type)}`.trim(),
        details: (row.after_json as Record<string, unknown>) || {},
      })),
    )
    const edgeItems = edgePage.items || []
    const mappedEdges: EdgeItem[] = edgeItems.map((row) => ({
      id: text(row.id),
      name: text(row.name),
      siteId: text(row.site_id),
      site_id: text(row.site_id),
      enrollmentStatus: text(row.enrollment_status),
      health: text(row.health),
      desiredRevision: Number(row.desired_revision || 0),
      activeRevision: Number(row.active_revision || 0),
      lastHeartbeat: text(row.last_heartbeat),
      softwareVersion: text(row.software_version) || undefined,
    }))
    setEdges(mappedEdges)
    const enrolled = mappedEdges.filter((row) => row.enrollmentStatus === 'ENROLLED')
    const siteCount = mappedResources.filter((item) => item.type === 'site').length
    if (enrolled.length) {
      setCollectorLabel(`Collector: ${enrolled[0].health || 'ENROLLED'}`)
    } else if (mappedEdges.length) {
      setCollectorLabel(`Collector: not enrolled (${mappedEdges[0].name || 'built-in collector'})`)
    } else if (siteCount === 0 && mappedEdges.length === 0) {
      setCollectorLabel('Collector: waiting for a site')
    } else {
      setCollectorLabel('Collector: not enrolled')
    }
    setDiagnostics(
      connectionRows
        .filter((row) => text(row.effective_health || row.health).toUpperCase() === 'DEGRADED' || text(row.last_error))
        .map((row) => ({
          id: text(row.id),
          connectionId: text(row.id),
          connectionName: text(row.name),
          protocol: protocolOf(text(row.protocol)),
          status: text(row.effective_health || row.health).toUpperCase() === 'DEGRADED' ? 'degraded' : 'critical',
          uptimeSeconds: 0,
          messagesReceived: Number(row.messages_per_min ?? 0) || 0,
          messagesDropped: 0,
          lastError: text(row.last_error),
        })),
    )
    // Reconcile latest values for ALL signals (chunked), merged by received_time.
    void fetchLatest(ids)
  }, [fetchLatest, isCenter])

  const refresh = useCallback(async () => {
    try {
      await loadMetadata()
      loadedOnceRef.current = true
      setLoadState('ready')
      setLoadError(null)
    } catch (error) {
      const message = error instanceof Error && error.message ? error.message : 'The server did not answer.'
      setLoadError(message)
      if (!loadedOnceRef.current) setLoadState('error')
      throw error
    }
  }, [loadMetadata])

  // A catalog change (another tab, another admin, an Edge catalog push) reloads the lists too.
  useCatalogSync(['resources', 'signals', 'connections', 'data_models'], () => {
    void refresh().catch((error) => console.warn('Catalog sync refresh failed', error))
  })

  const retryLoad = useCallback(async () => {
    if (!loadedOnceRef.current) setLoadState('loading')
    try {
      await refresh()
    } catch (error) {
      console.warn('Retry of the metadata load failed', error)
    }
  }, [refresh])

  // Initial load.
  useEffect(() => {
    void refresh().catch((error) => console.warn('Initial refresh failed', error))
  }, [refresh])

  // Metadata refresh: 30 s while push is available, 10 s otherwise, backing off (max 30 s) while the
  // appliance is unreachable; immediately once it answers again. Never wipes live values.
  useEffect(() => {
    if (!isStreaming) return
    const period = streamStatus === 'open' ? META_REFRESH_OPEN_MS : META_REFRESH_CLOSED_MS
    let active = true
    let timer: number | null = null
    const schedule = (delay: number) => {
      if (!active) return
      if (timer !== null) window.clearTimeout(timer)
      timer = window.setTimeout(tick, delay)
    }
    const tick = async () => {
      timer = null
      try {
        await refresh()
      } catch (error) {
        console.warn('Metadata refresh failed', error)
      }
      schedule(connectivityDelay(period))
    }
    schedule(connectivityDelay(period))
    const offRestored = onConnectivityRestored(() => schedule(0))
    return () => {
      active = false
      offRestored()
      if (timer !== null) window.clearTimeout(timer)
    }
  }, [isStreaming, refresh, streamStatus])

  // Push: subscribe to latest values of every known signal.
  const signalIdsKey = useMemo(() => signalMeta.map((item) => item.id).sort().join(','), [signalMeta])
  useEffect(() => {
    if (!isStreaming || !signalIdsKey) return
    const ids = signalIdsKey.split(',')
    const onLatest = (msg: LatestMsg) => {
      reportApiSuccess()
      const id = text(msg.signal_id)
      const current = liveRef.current.get(id)
      const acquired = text(msg.last_acquired_at || msg.received_time) || new Date().toISOString()
      const next: LiveState = {
        traceEvent: msg.trace_event,
        value: msg.value === undefined ? null : msg.value,
        quality: normalizeQuality(msg.effective_status ?? msg.quality),
        reasonCode: text(msg.reason_code),
        // Older servers do not send received_time: treat the push as "now" so it is not discarded.
        receivedTime: text(msg.received_time) || acquired,
        lastAcquiredAt: acquired,
        lastValueChangedAt:
          msg.last_value_changed_at != null
            ? text(msg.last_value_changed_at) || undefined
            : current?.lastValueChangedAt,
        sourceTime: msg.source_time !== undefined ? text(msg.source_time) : current?.sourceTime || '',
        evaluatedAt: msg.evaluated_at ? text(msg.evaluated_at) : current?.evaluatedAt,
        staleAfterMs: optNumber(msg.stale_after_ms) ?? current?.staleAfterMs,
        dataEpoch: optNumber(msg.data_epoch) ?? current?.dataEpoch,
        sourceHealth: msg.source_health ? text(msg.source_health) : current?.sourceHealth,
        connectionHealth: msg.connection_health ? text(msg.connection_health) : current?.connectionHealth,
        brokerHealth: msg.broker_health ? text(msg.broker_health) : current?.brokerHealth,
        storageHealth: msg.storage_health ? text(msg.storage_health) : current?.storageHealth,
        freshness: msg.freshness ? text(msg.freshness) : undefined,
        deliveryLagMs: optNumber(msg.delivery_lag_ms),
      }
      if (applyLive(id, next)) scheduleLiveFlush()
    }
    return subscribeSignals(ids, onLatest)
  }, [applyLive, isStreaming, scheduleLiveFlush, signalIdsKey])

  // Push: connection / edge health.
  useEffect(() => {
    const onHealth = (msg: HealthMsg) => {
      reportApiSuccess()
      const id = text(msg.id)
      if (msg.entity === 'connection') {
        setConnections((prev) =>
          prev.map((conn) => {
            if (conn.id !== id) return conn
            const health = msg.health != null ? text(msg.health).toUpperCase() : conn.health
            const effectiveHealth = msg.effective_health != null ? text(msg.effective_health).toUpperCase() : health
            const next: ConnectionItem = {
              ...conn,
              health,
              effectiveHealth,
              lastError: msg.last_error !== undefined ? text(msg.last_error) : conn.lastError,
              lastSuccessAt: msg.last_success_at !== undefined ? text(msg.last_success_at) : conn.lastSuccessAt,
              lastConnected: msg.last_success_at !== undefined ? text(msg.last_success_at) : conn.lastConnected,
            }
            next.status = connectionDisplayState(next)
            return next
          }),
        )
      } else if (msg.entity === 'edge') {
        setEdges((prev) =>
          prev.map((edge) =>
            edge.id === id
              ? {
                  ...edge,
                  health: text(msg.effective_health || msg.health) || edge.health,
                  lastHeartbeat: msg.last_success_at ? text(msg.last_success_at) : edge.lastHeartbeat,
                }
              : edge,
          ),
        )
      }
    }
    return subscribeHealth(onHealth)
  }, [])

  // Polling fallback: self-scheduled, one request wave in flight at a time.
  // Stream down -> poll every signal; stream up -> poll only ids the server does not push.
  useEffect(() => {
    if (!isStreaming) return
    let active = true
    let timer: number | null = null
    let inFlight = false
    const schedule = (delay: number) => {
      if (!active) return
      if (timer !== null) window.clearTimeout(timer)
      timer = window.setTimeout(tick, delay)
    }
    const tick = async () => {
      timer = null
      if (!active) return
      if (inFlight) {
        schedule(POLL_PARTIAL_MS)
        return
      }
      const ids = signalIdsRef.current
      const pushed = getPushedSignalIds()
      const pending = ids.filter((id) => !pushed.has(id))
      if (!pending.length) {
        schedule(POLL_PARTIAL_MS)
        return
      }
      inFlight = true
      try {
        await fetchLatest(pending)
      } finally {
        inFlight = false
      }
      schedule(connectivityDelay(pushed.size ? POLL_PARTIAL_MS : POLL_STREAM_DOWN_MS))
    }
    schedule(POLL_STREAM_DOWN_MS)
    const offCoverage = onPushCoverageChange(() => {
      if (!inFlight && timer === null) schedule(0)
    })
    const offRestored = onConnectivityRestored(() => {
      if (!inFlight) schedule(0)
    })
    const offResync = onStreamResync(() => {
      void fetchLatest(signalIdsRef.current)
    })
    return () => {
      active = false
      offCoverage()
      offRestored()
      offResync()
      if (timer !== null) window.clearTimeout(timer)
    }
  }, [fetchLatest, isStreaming])

  const addResource = async (resource: Partial<ResourceNode>, siteOptions?: { site_id?: string; create_site_timezone?: string }) => {
    const typeKey = (resource.type || 'machine').toLowerCase()
    const name = resource.name || 'Resource'
    const code = codeFrom(resource.code || name)
    const parent = allResources.find((item) => item.id === resource.parentId)
    const createSiteTimezone = siteOptions?.create_site_timezone || (typeKey === 'site' ? Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC' : undefined)
    const siteId = createSiteTimezone ? '' : siteOptions?.site_id || parent?.attributes?.siteId || ''
    const created = await api<{ id: string; code?: string; name?: string; site_id?: string | null; parent_id?: string | null; version?: number }>('/api/v1/resources', {
      method: 'POST',
      body: JSON.stringify({
        type_key: typeKey,
        code,
        name,
        site_id: typeKey === 'enterprise' || createSiteTimezone ? null : siteId || null,
        create_site_timezone: createSiteTimezone,
        parent_id: parent?.id || null,
        relation_code: 'CONTAINS',
        description: resource.description || '',
        properties: resource.attributes || {},
      }),
    })
    // Site creation does not auto-create fake edge (Review 4 S5.1)
    if (SITE_TYPE_KEYS.has(typeKey) || typeKey === 'enterprise') {
      await refresh() // sites and plant-typed scopes also change the scope lists
    } else {
      // R4-HS-01: "Creating…" waited for the full metadata reload (resources, signals, models,
      // audit, …), seconds on a busy appliance. Show the new resource at once; reload behind it.
      const node: ResourceNode = {
        id: text(created.id),
        name: text(created.name || name),
        type: typeKey as ResourceNode['type'],
        code: text(created.code || code),
        status: 'idle',
        parentId: created.parent_id ? text(created.parent_id) : parent?.id || undefined,
        attributes: { siteId: text(created.site_id || siteId), version: text(created.version || 1) },
      }
      setAllResources((prev) => (prev.some((item) => item.id === node.id) ? prev : [...prev, node]))
      void refresh().catch((error) => console.warn('Refresh after creating a resource failed', error))
    }
    setSelectedResourceId(created.id)
    if (!isCenter && SITE_TYPE_KEYS.has(typeKey)) {
      setCurrentPlant({
        id: created.id,
        name,
        code,
        zone: parent?.name || 'Site',
        status: 'operational',
        assetsCount: 1,
      })
    }
    return {}
  }

  const moveResource = async (resourceId: string, newParentId: string) => {
    const current = allResources.find((item) => item.id === resourceId)
    if (!current) return { success: false, error: 'Resource was not found.' }
    if (resourceId === newParentId) return { success: false, error: 'A resource cannot contain itself.' }
    try {
      await api(`/api/v1/resources/${resourceId}/move`, {
        method: 'POST',
        body: JSON.stringify({
          version: Number(current.attributes?.version || 1),
          parent_id: newParentId,
        }),
      })
      await refresh()
      return { success: true }
    } catch (error) {
      return { success: false, error: error instanceof Error ? error.message : 'Move failed' }
    }
  }

  const archiveResource = async (resourceId: string) => {
    try {
      await api(`/api/v1/resources/${resourceId}/archive`, { method: 'POST' })
      setAllResources((prev) => prev.filter((item) => item.id !== resourceId))
      void refresh()
      if (selectedResourceId === resourceId) {
        setSelectedResourceId('')
      }
      return { success: true }
    } catch (error) {
      return { success: false, error: error instanceof Error ? error.message : 'Archive failed' }
    }
  }

  const updateLayoutNode = (_id: string, _updates: Partial<LayoutMachineNode>) => undefined

  const connectionConfig = (draft: AcquisitionDraft): Record<string, unknown> => {
    const port = Number(draft.port)
    const interval_ms = draft.intervalMs
    if (draft.protocol === 'modbus') {
      return { host: draft.host, port, unit_id: Number(draft.extra || 1), timeout_ms: 3000, retries: 1, interval_ms }
    }
    if (draft.protocol === 'opcua') {
      const endpoint = draft.host.startsWith('opc.tcp://') ? draft.host : `opc.tcp://${draft.host}:${port}`
      return { endpoint, security_mode: 'None', security_policy: 'None', anonymous: true, interval_ms }
    }
    if (draft.protocol === 'mqtt') {
      const topic = draft.extra.trim()
      return {
        host: draft.host,
        port,
        anonymous: draft.mqttAnonymous !== false,
        topics: topic ? [topic] : [],
        qos: draft.mqttQos ?? 1,
        protocol_version: draft.mqttVersion || '3.1.1',
        client_id: draft.mqttClientId || undefined,
        keepalive: draft.mqttKeepalive ?? 60,
        clean_session: true,
        tls: Boolean(draft.mqttTls),
        interval_ms,
      }
    }
    const url = draft.host.startsWith('http') ? new URL(draft.host) : null
    return {
      base_url: url ? `${url.protocol}//${url.host}` : `http://${draft.host}:${port}`,
      path: url?.pathname || draft.extra || '/',
      auth: 'none',
      timeout_ms: 5000,
      interval_ms,
    }
  }

  const prepareAcquisition = async (draft: AcquisitionDraft): Promise<PreparedConnection> => {
    const resource = allResources.find((item) => item.id === draft.resourceId)
    const siteId = resource?.attributes?.siteId
    if (!resource || !siteId) throw new Error('Choose a resource that belongs to a site.')
    if (draft.protocol === 'mqtt' && !draft.extra.trim()) throw new Error('MQTT needs one topic.')
    if (!draft.host.trim()) throw new Error('The endpoint is required.')
    const created = await api<{ id: string; jobs?: Array<{ id: string }> }>('/api/v1/connections', {
      method: 'POST',
      body: JSON.stringify({
        name: draft.name || `${draft.protocol} ${draft.host}`,
        site_id: siteId,
        protocol: storedProtocol(draft.protocol),
        config: connectionConfig(draft),
      }),
    })
    const jobId = created.jobs?.[0]?.id
    if (!jobId) throw new Error('The collector did not create an acquisition job.')
    await refresh()
    return { connectionId: created.id, jobId, edgeId: '' }
  }

  const commissionAcquisition = async (connectionId: string) => {
    const result = await runConnectionTest(connectionId, { mode: 'FULL' })
    return {
      passed: result.passed,
      errorCode: result.errorCode,
      stages: result.stages.map((stage) => ({
        name: stage.stage,
        status: stage.status,
        latency: stage.duration_ms ?? undefined,
      })),
    }
  }

  const activateAcquisition = async (prepared: PreparedConnection, draft: AcquisitionDraft) => {
    const native = (value: string) => {
      const name = value.toLowerCase()
      if (name.includes('float')) return 'float32'
      if (name.includes('bool')) return 'bool'
      if (name.includes('int')) return 'uint16'
      return 'float32'
    }
    const canonical = (value: string) => {
      const kind = native(value)
      if (kind === 'bool') return 'bool'
      if (kind === 'uint16') return 'int64'
      return 'float64'
    }
    await api('/api/v1/signals/bulk', {
      method: 'POST',
      body: JSON.stringify({
        resource_id: draft.resourceId,
        atomic: true,
        items: draft.fields.map((field) => ({
          key: codeFrom(field.name),
          name: field.name,
          data_type: canonical(field.dataType),
          unit: field.unit,
          expected_interval_ms: draft.intervalMs,
          source_field: {
            acquisition_job_id: prepared.jobId,
            address_kind: draft.protocol === 'modbus' ? 'modbus_register' : draft.protocol,
            address:
              draft.protocol === 'modbus'
                ? { offset: Number(field.address), register_area: 'holding', native_type: native(field.dataType), word_order: 'big' }
                : draft.protocol === 'opcua'
                  ? { node_id: field.address }
                  : draft.protocol === 'mqtt'
                    ? { topic: draft.extra, jsonpath: field.address, qos: 1 }
                    : { path: connectionConfig(draft).path, jsonpath: field.address },
          },
        })),
      }),
    })
    await refresh()
  }

  const testConnection = async (id: string) => {
    const result = await runConnectionTest(id, { mode: 'CONNECTIVITY' })
    const latency = result.stages.reduce((sum, stage) => sum + (Number(stage.duration_ms) || 0), 0)
    return { success: result.passed, latency, result }
  }

  const deleteConnection = async (connectionId: string) => {
    await api(`/api/v1/connections/${connectionId}`, { method: 'DELETE' })
    await refresh()
  }

  const value: AppContextType = {
    loadState,
    latestValuesLoaded,
    loadError,
    retryLoad,
    refresh,
    isDemoMode: false,
    demoScenario: 'healthy',
    setDemoScenario: () => undefined,
    availablePlants: plants.length ? plants : [EMPTY_PLANT],
    currentPlant,
    setCurrentPlant,
    resources,
    connections: scopedConnections,
    edges,
    signals: scopedSignals,
    installationSignalStates,
    layoutNodes,
    dataModels,
    activities,
    diagnostics,
    scopedResources: resources,
    scopedConnections,
    scopedSignals,
    selectedResourceId,
    setSelectedResourceId,
    selectedConnectionId,
    setSelectedConnectionId,
    selectedSignalId,
    setSelectedSignalId,
    isStreaming,
    setIsStreaming,
    searchOpen,
    setSearchOpen,
    searchQuery,
    setSearchQuery,
    collectorLabel,
    resetToReference: () => undefined,
    addResource,
    moveResource,
    archiveResource,
    updateLayoutNode,
    testConnection,
    runDeterministicConnectionTest: async (id, _scenario) => {
      const outcome = await testConnection(id)
      return { overallStatus: outcome.success ? 'PASS' : 'FAIL', latency: outcome.latency, steps: [] }
    },
    prepareAcquisition,
    commissionAcquisition,
    activateAcquisition,
    deleteConnection,
    addSignal: () => undefined,
    bulkDeleteSignals: () => ({
      count: 0,
      undo: () => undefined,
    }),
    saveCalculatedSignal: () => undefined,
  }

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>
}

export function useApp(): AppContextType {
  const context = useContext(AppContext)
  if (!context) throw new Error('useApp must be used inside AppProvider')
  return context
}
