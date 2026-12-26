import { storageActions } from './access';
import { storageObjectPath } from '../../lib/storageRoutes';
import { formatRetention } from './recordingFormat';
import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  Activity,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Copy,
  Edit,
  ExternalLink,
  Loader2,
  MoreVertical,
  PanelRightOpen,
  Pause,
  Play,
  Plus,
  Settings2,
  Shield,
} from 'lucide-react';
import { Button } from '../../components/common/Button';
import type { MenuItem } from '../../components/common/MenuButton';
import {
  StorageCatalogRow,
  StorageObjectStatus,
  TDDatabase,
  TDObjectType,
  TDStable,
  TDSubtable,
  getTDStorageCatalog,
  isSystemStorageName,
  listDatabases,
  listStables,
  listSubtables,
  pauseStorageObject,
  resumeStorageObject,
} from '../../lib/storagePhysicalApi';
import { StorageLifecycleDialog, LifecycleTarget, lifecycleTargetOf, isProtectedTarget } from './StorageLifecycleDialog';
import { EmptyState, ErrorBanner, FilterBar, LoadingBlock, SearchInput, TimeCell, selectCls } from '../historian/hsUi';
import { notifyCatalogChanged } from '../../lib/catalogSync';
import { StorageStatusBadge, StorageTypeIcon, displayLabelOf, historianLinkFor, recordingText } from './objectViews';

const PAGE_SIZE = 25;
const SUBTABLE_TREE_PAGE_LIMIT = 100;

export type ObjectTypeFilter = 'all' | 'database' | 'stable' | 'subtable';

interface StorageObjectsTableProps {
  writable: boolean;
  selectedObjectId?: string | null;
  onSelectObject: (objectId: string) => void;
  onRefresh: () => void;
  refreshVersion: number;
  onLoadingChange: (loading: boolean) => void;
  typeFilter: ObjectTypeFilter;
  onTypeFilter: (t: ObjectTypeFilter) => void;
  statusFilter: string;
  onStatusFilter: (s: string) => void;
  onNotice: (message: string, tone?: 'info' | 'success' | 'error') => void;
}

interface SelectableRef {
  id: string;
  physical_name: string;
  status: StorageObjectStatus;
}

interface StableBranchState {
  items: TDStable[];
  loading: boolean;
  includeSystem: boolean;
  error?: unknown;
}

interface SubtableBranchState {
  items: TDSubtable[];
  total: number;
  nextCursor: string | null;
  loading: boolean;
  loadingMore: boolean;
  error?: unknown;
}

function parseDbFromObjectId(id: string): string {
  if (id.startsWith('db:')) return id.slice(3);
  if (id.startsWith('db/')) return id.slice(3);
  const rest = id.replace(/^(stable|subtable)[:/]/, '');
  return rest.includes('.') ? rest.split('.')[0] : '';
}

function canonicalSubtableId(sub: TDSubtable): string {
  return sub.id.startsWith('subtable:') ? sub.id : `subtable:${sub.database_name}.${sub.physical_name}`;
}

function canonicalStableId(st: TDStable): string {
  return st.id.startsWith('stable:') ? st.id : `stable:${st.database_name}.${st.physical_name}`;
}

/** Icon-only "⋮" row menu with the MenuButton behaviour (outside click / Esc close, arrow keys). */
const RowMenu: React.FC<{ items: MenuItem[]; label: string }> = ({ items, label }) => {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const btnRef = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  useEffect(() => {
    if (!open) return;
    const onPointer = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setOpen(false);
        btnRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', onPointer);
    document.addEventListener('keydown', onKey);
    rootRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]:not([disabled])')?.focus();
    return () => {
      document.removeEventListener('mousedown', onPointer);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);
  const move = (e: React.KeyboardEvent) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const nodes = Array.from(rootRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not([disabled])') || []);
    if (!nodes.length) return;
    const i = nodes.indexOf(document.activeElement as HTMLButtonElement);
    nodes[e.key === 'ArrowDown' ? (i + 1) % nodes.length : (i - 1 + nodes.length) % nodes.length].focus();
  };
  return (
    <div className="relative inline-block" ref={rootRef} onClick={(e) => e.stopPropagation()}>
      <button
        ref={btnRef}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={label}
        title="More actions"
        onClick={() => setOpen((v) => !v)}
        className="p-1.5 rounded-lg text-[#657794] hover:text-[#111B37] hover:bg-[#EEF2F6]"
      >
        <MoreVertical className="w-4 h-4" />
      </button>
      {open && (
        <div
          id={menuId}
          role="menu"
          aria-label={label}
          onKeyDown={move}
          className="absolute right-0 top-full mt-1 min-w-[220px] rounded-xl bg-white border border-[#D4DFEC] shadow-xl py-1.5 z-30 text-left"
        >
          {items.map((item) =>
            item.key.startsWith('sep') ? (
              <div key={item.key} className="my-1 border-t border-[#F1F5FA]" role="separator" />
            ) : (
              <button
                key={item.key}
                type="button"
                role="menuitem"
                disabled={item.disabled}
                title={item.hint}
                onClick={() => {
                  setOpen(false);
                  item.onSelect();
                }}
                className={`w-full text-left px-3 py-2 flex items-center gap-2.5 text-[13px] outline-none disabled:opacity-45 disabled:cursor-not-allowed focus-visible:bg-[#F1F5FA] ${
                  item.danger ? 'text-[#DB2028] hover:bg-[#FFF5F5]' : 'text-[#334568] hover:bg-[#F8FAFC]'
                }`}
              >
                {item.icon && (
                  <span className="w-4 h-4 flex items-center justify-center shrink-0" aria-hidden="true">
                    {item.icon}
                  </span>
                )}
                <span>{item.label}</span>
              </button>
            ),
          )}
        </div>
      )}
    </div>
  );
};

const TYPE_LABEL: Record<string, string> = { database: 'Database', stable: 'Supertable', subtable: 'Subtable' };

export const StorageObjectsTable: React.FC<StorageObjectsTableProps> = ({
  writable,
  selectedObjectId,
  onSelectObject,
  onRefresh,
  refreshVersion,
  onLoadingChange,
  typeFilter,
  onTypeFilter,
  statusFilter,
  onStatusFilter,
  onNotice,
}) => {
  const navigate = useNavigate();
  const location = useLocation();
  const from = `${location.pathname}${location.search}`;
  // ?q= prefills the search (e.g. the bulk wizard's "Open in Objects table" for its name prefix).
  const urlQ = (new URLSearchParams(location.search).get('q') || '').slice(0, 200);
  const [search, setSearch] = useState(urlQ);
  const lastUrlQRef = useRef(urlQ);
  useEffect(() => {
    if (urlQ !== lastUrlQRef.current) {
      lastUrlQRef.current = urlQ;
      setSearch(urlQ);
      setPage(1);
    }
  }, [urlQ]);

  const [showSystemObjects, setShowSystemObjects] = useState(false);

  // Tree browse mode state (Database -> Supertable -> Subtable)
  const [allDatabases, setDatabases] = useState<TDDatabase[]>([]);
  const [dbsLoaded, setDbsLoaded] = useState(false);
  const [dbsLoading, setDbsLoading] = useState(true);
  const [dbsError, setDbsError] = useState<unknown>(null);

  const [expandedDbs, setExpandedDbs] = useState<Set<string>>(() => new Set());
  const defaultDbExpandedRef = useRef(false);
  const [stablesByDb, setStablesByDb] = useState<Record<string, StableBranchState>>({});
  const stablesByDbRef = useRef(stablesByDb);
  stablesByDbRef.current = stablesByDb;

  const [expandedStables, setExpandedStables] = useState<Set<string>>(() => new Set());
  const [subtablesByStable, setSubtablesByStable] = useState<Record<string, SubtableBranchState>>({});
  const subtablesByStableRef = useRef(subtablesByStable);
  subtablesByStableRef.current = subtablesByStable;

  // Backend search & filter mode state
  const [page, setPage] = useState(1);
  const [items, setItems] = useState<StorageCatalogRow[]>([]);
  const [total, setTotal] = useState(0);
  const [catalogLoaded, setCatalogLoaded] = useState(false);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState<unknown>(null);

  const [lifecycle, setLifecycle] = useState<LifecycleTarget | null>(null);
  const [selection, setSelection] = useState<Map<string, SelectableRef>>(new Map());
  const [bulkBusy, setBulkBusy] = useState<{ action: 'pause' | 'resume'; done: number; total: number } | null>(null);

  const filtersActive = Boolean(search.trim() || typeFilter !== 'all' || statusFilter !== 'all');

  const databases = useMemo(
    () => allDatabases.filter((db) => filtersActive || showSystemObjects || !(db.is_system || db.is_tenant_default)),
    [allDatabases, filtersActive, showSystemObjects],
  );

  useEffect(() => setPage(1), [typeFilter, statusFilter]);
  useEffect(() => {
    if (!writable) {
      setSelection(new Map());
      setLifecycle(null);
    }
  }, [writable]);

  const loadStablesForDb = useCallback(async (dbName: string, includeSystem: boolean, signal?: AbortSignal) => {
    setStablesByDb((prev) => ({
      ...prev,
      [dbName]: { items: prev[dbName]?.items || [], loading: true, includeSystem, error: null },
    }));
    try {
      const res = await listStables({ database: dbName, include_system: includeSystem }, signal);
      if (signal?.aborted) return;
      setStablesByDb((prev) => ({
        ...prev,
        [dbName]: { items: Array.isArray(res?.items) ? res.items : [], loading: false, includeSystem, error: null },
      }));
    } catch (err) {
      if (signal?.aborted) return;
      setStablesByDb((prev) => ({
        ...prev,
        [dbName]: { items: prev[dbName]?.items || [], loading: false, includeSystem, error: err },
      }));
    }
  }, []);

  const loadSubtablesForStable = useCallback(
    async (dbName: string, stableName: string, cursor?: string | null, signal?: AbortSignal) => {
      const key = `${dbName}.${stableName}`;
      setSubtablesByStable((prev) => ({
        ...prev,
        [key]: {
          items: prev[key]?.items || [],
          total: prev[key]?.total ?? 0,
          nextCursor: prev[key]?.nextCursor ?? null,
          loading: !cursor,
          loadingMore: Boolean(cursor),
          error: null,
        },
      }));
      try {
        const res = await listSubtables(
          {
            database: dbName,
            stable: stableName,
            limit: SUBTABLE_TREE_PAGE_LIMIT,
            ...(cursor ? { cursor } : {}),
          },
          signal,
        );
        if (signal?.aborted) return;
        const fetched = Array.isArray(res?.items) ? res.items : [];
        setSubtablesByStable((prev) => {
          const existing = cursor ? prev[key]?.items || [] : [];
          const seen = new Set(existing.map((s) => s.physical_name));
          const combined = [...existing, ...fetched.filter((s) => !seen.has(s.physical_name))];
          return {
            ...prev,
            [key]: {
              items: combined,
              total: typeof res?.total === 'number' ? res.total : combined.length,
              nextCursor: res?.next_cursor ?? null,
              loading: false,
              loadingMore: false,
              error: null,
            },
          };
        });
      } catch (err) {
        if (signal?.aborted) return;
        setSubtablesByStable((prev) => ({
          ...prev,
          [key]: {
            items: prev[key]?.items || [],
            total: prev[key]?.total ?? 0,
            nextCursor: prev[key]?.nextCursor ?? null,
            loading: false,
            loadingMore: false,
            error: err,
          },
        }));
      }
    },
    [],
  );

  // Load Level 0 Databases (also needed to resolve breadcrumbs in search mode)
  const expandedDbsRef = useRef(expandedDbs);
  expandedDbsRef.current = expandedDbs;
  const expandedStablesRef = useRef(expandedStables);
  expandedStablesRef.current = expandedStables;

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setDbsLoading(true);
    setDbsError(null);
    if (!filtersActive) onLoadingChange(true);

    listDatabases()
      .then((res) => {
        if (!active) return;
        const dbs = Array.isArray(res?.items) ? res.items : [];
        setDatabases(dbs);
        setDbsLoaded(true);

        let openDbs = expandedDbsRef.current;
        if (!defaultDbExpandedRef.current && dbs.length > 0) {
          defaultDbExpandedRef.current = true;
          const primary = dbs.find((d) => !d.is_tenant_default && !d.is_system);
          if (primary) {
            openDbs = new Set([primary.physical_name]);
            setExpandedDbs(openDbs);
          }
        }

        // Refresh open DB branches when databases load or refreshVersion increments
        openDbs.forEach((dbName) => {
          void loadStablesForDb(dbName, filtersActive ? true : showSystemObjects, controller.signal);
        });
        expandedStablesRef.current.forEach((stKey) => {
          const dot = stKey.indexOf('.');
          if (dot > 0) {
            void loadSubtablesForStable(stKey.slice(0, dot), stKey.slice(dot + 1), null, controller.signal);
          }
        });
      })
      .catch((err) => {
        if (active) setDbsError(err);
      })
      .finally(() => {
        if (!active) return;
        setDbsLoading(false);
        if (!filtersActive) onLoadingChange(false);
      });

    return () => {
      active = false;
      controller.abort();
      if (!filtersActive) onLoadingChange(false);
    };
  }, [refreshVersion]); // eslint-disable-line react-hooks/exhaustive-deps

  // Re-fetch stables for expanded DBs when Show system objects changes in tree mode
  useEffect(() => {
    if (!dbsLoaded || filtersActive) return;
    const controller = new AbortController();
    expandedDbs.forEach((dbName) => {
      void loadStablesForDb(dbName, showSystemObjects, controller.signal);
    });
    return () => controller.abort();
  }, [showSystemObjects, dbsLoaded, filtersActive, loadStablesForDb]); // eslint-disable-line react-hooks/exhaustive-deps

  // Backend Search & Filter Mode (handles cursor page 2+ subtables in collapsed branches and status=ERROR)
  useEffect(() => {
    if (!filtersActive) {
      setCatalogLoading(false);
      return;
    }
    const controller = new AbortController();
    const params = new URLSearchParams({
      page: String(page),
      page_size: String(PAGE_SIZE),
      search: search.trim(),
    });
    if (typeFilter !== 'all') params.set('object_type', typeFilter);
    if (statusFilter !== 'all') params.set('status', statusFilter);

    setCatalogLoading(true);
    setCatalogError(null);
    onLoadingChange(true);

    const timer = window.setTimeout(() => {
      getTDStorageCatalog(params, controller.signal)
        .then((result) => {
          if (controller.signal.aborted) return;
          const lastPage = Math.max(1, Math.ceil(result.total / PAGE_SIZE));
          if (page > lastPage) setPage(lastPage);
          const rows = Array.isArray(result.items) ? result.items : [];
          setItems(rows);
          setTotal(result.total);
          setCatalogLoaded(true);

          // Ensure parent DBs' stables are loaded so we can resolve Database › Supertable breadcrumbs & auto-expand
          const matchedDbs = new Set<string>();
          rows.forEach((r) => {
            const dbName = parseDbFromObjectId(r.id);
            if (dbName) matchedDbs.add(dbName);
          });
          if (matchedDbs.size > 0) {
            setExpandedDbs((prev) => {
              const next = new Set(prev);
              matchedDbs.forEach((db) => next.add(db));
              return next;
            });
            matchedDbs.forEach((dbName) => {
              const branch = stablesByDbRef.current[dbName];
              if (!branch || (!branch.loading && branch.items.length === 0)) {
                void loadStablesForDb(dbName, true, controller.signal);
              }
            });
          }
        })
        .catch((err) => {
          if (!controller.signal.aborted) setCatalogError(err);
        })
        .finally(() => {
          if (controller.signal.aborted) return;
          setCatalogLoading(false);
          onLoadingChange(false);
        });
    }, 180);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
      onLoadingChange(false);
    };
  }, [filtersActive, search, typeFilter, statusFilter, page, refreshVersion, onLoadingChange, loadStablesForDb]);

  // Auto-expand matching STables once stablesByDb finishes resolving in search mode
  useEffect(() => {
    if (!filtersActive || items.length === 0) return;
    const toExpand: string[] = [];
    items.forEach((row) => {
      if (row.object_type !== 'subtable' || !row.parent_name) return;
      const dbName = parseDbFromObjectId(row.id);
      if (!dbName) return;
      const sts = stablesByDb[dbName]?.items || [];
      const match = sts.find((st) => st.physical_name === row.parent_name || displayLabelOf(st) === row.parent_name);
      if (match) toExpand.push(`${dbName}.${match.physical_name}`);
    });
    if (toExpand.length > 0) {
      setExpandedStables((prev) => {
        if (toExpand.every((k) => prev.has(k))) return prev;
        const next = new Set(prev);
        toExpand.forEach((k) => next.add(k));
        return next;
      });
    }
  }, [filtersActive, items, stablesByDb]);

  // Ensure any expanded STable (including branches auto-expanded during Search) has subtables loaded in Tree mode
  useEffect(() => {
    if (filtersActive || !dbsLoaded) return;
    expandedStables.forEach((key) => {
      const existing = subtablesByStableRef.current[key];
      if (!existing) {
        const dot = key.indexOf('.');
        if (dot > 0) void loadSubtablesForStable(key.slice(0, dot), key.slice(dot + 1));
      }
    });
  }, [filtersActive, dbsLoaded, expandedStables, loadSubtablesForStable]);

  const dbLabelByName = useMemo(() => {
    const map = new Map<string, string>();
    databases.forEach((d) => map.set(d.physical_name, displayLabelOf(d, d.physical_name)));
    return map;
  }, [databases]);

  // The tenant database is browsed under a friendly alias but DDL and Historian tokens use the
  // physical name; show both in the Location cell so the two never look like different databases.
  const dbPhysicalByName = useMemo(() => {
    const map = new Map<string, string>();
    databases.forEach((d) => map.set(displayLabelOf(d, d.physical_name), d.physical_name));
    return map;
  }, [databases]);

  const resolveBreadcrumb = useCallback(
    (row: StorageCatalogRow): { dbLabel: string; stableLabel: string } => {
      const dbName = parseDbFromObjectId(row.id);
      const dbLabel = dbLabelByName.get(dbName) || dbName;
      if (row.object_type === 'database') return { dbLabel: '', stableLabel: '' };
      if (row.object_type === 'stable') return { dbLabel, stableLabel: '' };
      const sts = stablesByDb[dbName]?.items || [];
      const matched = row.parent_name
        ? sts.find((st) => st.physical_name === row.parent_name || displayLabelOf(st) === row.parent_name)
        : undefined;
      const stableLabel = matched ? displayLabelOf(matched, matched.physical_name) : row.parent_name || '';
      return { dbLabel, stableLabel };
    },
    [dbLabelByName, stablesByDb],
  );

  const toggleDb = useCallback(
    (dbName: string) => {
      const willOpen = !expandedDbsRef.current.has(dbName);
      setExpandedDbs((prev) => {
        const next = new Set(prev);
        if (next.has(dbName)) next.delete(dbName);
        else next.add(dbName);
        return next;
      });
      if (willOpen) {
        const branch = stablesByDbRef.current[dbName];
        if (!branch || (!branch.loading && (branch.error != null || branch.includeSystem !== showSystemObjects))) {
          void loadStablesForDb(dbName, showSystemObjects);
        }
      }
    },
    [loadStablesForDb, showSystemObjects],
  );

  const toggleStable = useCallback(
    (dbName: string, stName: string) => {
      const key = `${dbName}.${stName}`;
      const willOpen = !expandedStablesRef.current.has(key);
      setExpandedStables((prev) => {
        const next = new Set(prev);
        if (next.has(key)) next.delete(key);
        else next.add(key);
        return next;
      });
      if (willOpen) {
        const existing = subtablesByStableRef.current[key];
        if (!existing || (!existing.loading && existing.error != null)) {
          void loadSubtablesForStable(dbName, stName);
        }
      }
    },
    [loadSubtablesForStable],
  );

  const visibleStablesForDb = useCallback(
    (dbName: string): TDStable[] => {
      const raw = stablesByDb[dbName]?.items || [];
      return showSystemObjects ? raw : raw.filter((st) => !st.is_system && !isSystemStorageName(st.physical_name));
    },
    [stablesByDb, showSystemObjects],
  );

  const expandAllStables = useCallback(() => {
    const keys: { db: string; st: string; key: string }[] = [];
    databases.forEach((db) => {
      if (!expandedDbs.has(db.physical_name)) return;
      visibleStablesForDb(db.physical_name).forEach((st) => {
        keys.push({ db: db.physical_name, st: st.physical_name, key: `${db.physical_name}.${st.physical_name}` });
      });
    });
    if (keys.length === 0) return;
    setExpandedStables((prev) => {
      const next = new Set(prev);
      keys.forEach((k) => next.add(k.key));
      return next;
    });
    keys.forEach((k) => {
      if (!subtablesByStableRef.current[k.key]) {
        void loadSubtablesForStable(k.db, k.st);
      }
    });
  }, [databases, expandedDbs, visibleStablesForDb, loadSubtablesForStable]);

  const collapseAllStables = useCallback(() => {
    setExpandedStables(new Set());
  }, []);

  // Collect visible selectable user subtables (for Select all checkbox in both Tree & Search modes)
  const visibleSelectableSubtables: SelectableRef[] = useMemo(() => {
    if (filtersActive) {
      return items
        .filter((r) => r.object_type === 'subtable' && !isProtectedTarget(lifecycleTargetOf(r.id)))
        .map((r) => ({ id: r.id, physical_name: r.physical_name, status: r.status }));
    }
    const list: SelectableRef[] = [];
    databases.forEach((db) => {
      if (!expandedDbs.has(db.physical_name)) return;
      visibleStablesForDb(db.physical_name).forEach((st) => {
        const key = `${db.physical_name}.${st.physical_name}`;
        if (!expandedStables.has(key)) return;
        const subs = subtablesByStable[key]?.items || [];
        subs.forEach((sub) => {
          const objId = canonicalSubtableId(sub);
          if (!sub.is_system && !isProtectedTarget(lifecycleTargetOf(objId))) {
            list.push({ id: objId, physical_name: sub.physical_name, status: sub.status });
          }
        });
      });
    });
    return list;
  }, [filtersActive, items, databases, expandedDbs, expandedStables, subtablesByStable, visibleStablesForDb]);

  const allShownSelected =
    visibleSelectableSubtables.length > 0 && visibleSelectableSubtables.every((r) => selection.has(r.id));
  const selected = Array.from(selection.values());

  const toggleSelect = (ref: SelectableRef) => {
    const next = new Map(selection);
    if (next.has(ref.id)) next.delete(ref.id);
    else next.set(ref.id, ref);
    setSelection(next);
  };

  const runBulk = async (action: 'pause' | 'resume') => {
    if (!writable) return;
    const targets = selected.filter((r) => (action === 'pause' ? r.status === 'ACTIVE' : r.status !== 'ACTIVE'));
    if (!targets.length) {
      onNotice(action === 'pause' ? 'None of the selected subtables is recording.' : 'All selected subtables are already recording.');
      return;
    }
    setBulkBusy({ action, done: 0, total: targets.length });
    let ok = 0;
    const failed: string[] = [];
    for (const r of targets) {
      try {
        if (action === 'pause') await pauseStorageObject(r.id);
        else await resumeStorageObject(r.id);
        ok += 1;
      } catch {
        failed.push(r.physical_name);
      }
      setBulkBusy({ action, done: ok + failed.length, total: targets.length });
    }
    setBulkBusy(null);
    setSelection(new Map());
    if (ok) notifyCatalogChanged('storage');
    onNotice(
      `${action === 'pause' ? 'Recording paused' : 'Recording started'} for ${ok} of ${targets.length} subtable${targets.length === 1 ? '' : 's'}${
        failed.length ? `. Failed: ${failed.slice(0, 5).join(', ')}${failed.length > 5 ? '…' : ''}` : ''
      }`,
      failed.length ? 'error' : 'success',
    );
    onRefresh();
  };

  const menuItemsFor = (obj: { id: string; object_type: TDObjectType; physical_name: string; status?: StorageObjectStatus }): MenuItem[] => {
    const target = lifecycleTargetOf(obj.id, obj.status);
    const locked = isProtectedTarget(target);
    const ref = obj.id.replace(/^(stable|subtable):/, '');
    const list: MenuItem[] = [
      {
        key: 'view',
        label: 'View details',
        icon: <ExternalLink className="w-3.5 h-3.5" />,
        onSelect: () => navigate(storageObjectPath(obj.id), { state: { from } }),
      },
    ];
    if (!locked) {
      list.push({
        key: 'edit',
        label: 'Edit',
        icon: <Edit className="w-3.5 h-3.5" />,
        onSelect: () => navigate(`/historian/storage/edit/${encodeURIComponent(obj.id)}`, { state: { from } }),
      });
    }
    if (obj.object_type === 'subtable') {
      list.push({
        key: 'hist',
        label: 'Open in Historian',
        icon: <Activity className="w-3.5 h-3.5" />,
        onSelect: () => navigate(historianLinkFor(obj.id)),
      });
      if (!locked) {
        list.push({
          key: 'dup',
          label: 'Duplicate',
          icon: <Copy className="w-3.5 h-3.5" />,
          onSelect: () => navigate(`/historian/storage/create?kind=subtable&duplicate=${encodeURIComponent(obj.id)}`, { state: { from } }),
        });
      }
    }
    if (obj.object_type === 'database') {
      list.push({
        key: 'newst',
        label: 'Create supertable here',
        icon: <Plus className="w-3.5 h-3.5" />,
        onSelect: () => navigate(`/historian/storage/create?kind=stable&database=${encodeURIComponent(obj.physical_name)}`, { state: { from } }),
      });
    }
    if (obj.object_type === 'stable' && !locked) {
      list.push(
        {
          key: 'newsub',
          label: 'Create subtable here',
          icon: <Plus className="w-3.5 h-3.5" />,
          onSelect: () => navigate(`/historian/storage/create?kind=subtable&stable=${encodeURIComponent(ref)}`, { state: { from } }),
        },
        {
          key: 'bulk',
          label: 'Subtables from Data Models',
          icon: <Plus className="w-3.5 h-3.5" />,
          onSelect: () => navigate(`/historian/storage/bulk?stable=${encodeURIComponent(ref)}`, { state: { from } }),
        },
        {
          key: 'dupst',
          label: 'Duplicate',
          icon: <Copy className="w-3.5 h-3.5" />,
          onSelect: () => navigate(`/historian/storage/create?kind=stable&duplicate=${encodeURIComponent(obj.id)}`, { state: { from } }),
        },
      );
    }
    list.push({ key: 'sep1', label: '', onSelect: () => undefined });
    list.push({
      key: 'life',
      label: locked ? 'System object (read-only)' : 'Pause / Retire / Delete…',
      icon: <Settings2 className="w-3.5 h-3.5" />,
      danger: !locked,
      onSelect: () => setLifecycle(target),
    });
    return storageActions(list, writable);
  };

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const first = total === 0 ? 0 : (page - 1) * PAGE_SIZE + 1;
  const last = Math.min(total, page * PAGE_SIZE);

  const treeTotalLabel = useMemo(() => {
    const dbCount = databases.length;
    const stableCount = databases.reduce((s, d) => s + (d.stable_count ?? 0), 0);
    const subtableCount = databases.reduce((s, d) => s + (d.subtable_count ?? 0), 0);
    return `${dbCount} database${dbCount === 1 ? '' : 's'} · ${stableCount} supertable${stableCount === 1 ? '' : 's'} · ${subtableCount.toLocaleString()} subtable${subtableCount === 1 ? '' : 's'}`;
  }, [databases]);

  return (
    <div className="space-y-3">
      <FilterBar>
        <SearchInput
          className="flex-1 min-w-[200px]"
          value={search}
          onChange={(v) => {
            setSearch(v.slice(0, 200));
            setPage(1);
          }}
          placeholder="Search by name, e.g. st_equipment_state_t101"
          ariaLabel="Search storage objects"
        />
        <select aria-label="Filter by type" value={typeFilter} onChange={(e) => onTypeFilter(e.target.value as ObjectTypeFilter)} className={selectCls}>
          <option value="all">All types</option>
          <option value="database">Databases</option>
          <option value="stable">Supertables</option>
          <option value="subtable">Subtables</option>
        </select>
        <select aria-label="Filter by status" value={statusFilter} onChange={(e) => onStatusFilter(e.target.value)} className={selectCls}>
          <option value="all">All statuses</option>
          <option value="ACTIVE">Active</option>
          <option value="PAUSED">Paused</option>
          <option value="RETIRED">Retired</option>
          <option value="DRAFT">Draft</option>
          <option value="OUT_OF_SYNC">Out of sync</option>
          <option value="ERROR">Error (write errors)</option>
        </select>
        {!filtersActive && (
          <>
            <label className="inline-flex items-center gap-1.5 text-[12px] font-medium text-[#334568] px-2 py-1 rounded-lg border border-[#D4DFEC] bg-white cursor-pointer select-none">
              <input
                type="checkbox"
                checked={showSystemObjects}
                onChange={(e) => {
                  setSelection(new Map());
                  setShowSystemObjects(e.target.checked);
                }}
                className="rounded border-[#D4DFEC] text-[#2A82E7] focus:ring-[#2A82E7]"
              />
              <span>Show system storage</span>
            </label>
            <Button size="sm" variant="outline" onClick={expandAllStables}>
              Expand STables
            </Button>
            {expandedStables.size > 0 && (
              <Button size="sm" variant="ghost" onClick={collapseAllStables}>
                Collapse all
              </Button>
            )}
          </>
        )}
        {filtersActive && (
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              setSearch('');
              onTypeFilter('all');
              onStatusFilter('all');
            }}
          >
            Clear
          </Button>
        )}
        <span className="ml-auto text-[11px] text-[#657794]" aria-live="polite">
          {filtersActive
            ? catalogLoaded
              ? `${total.toLocaleString()} object${total === 1 ? '' : 's'} match · includes system storage`
              : ''
            : dbsLoaded
              ? treeTotalLabel
              : ''}
        </span>
      </FilterBar>

      {writable && (selection.size > 0 || visibleSelectableSubtables.length > 0) && (
        <div
          role="toolbar"
          aria-label="Selection"
          className={`flex flex-wrap items-center gap-2 rounded-xl px-3 py-2 text-[12px] ${
            selection.size ? 'bg-blue-50/70 border border-blue-100' : ''
          }`}
        >
          <label className="inline-flex items-center gap-2 font-semibold text-[#334568] cursor-pointer">
            <input
              type="checkbox"
              checked={allShownSelected}
              disabled={visibleSelectableSubtables.length === 0}
              onChange={() => {
                const next = new Map(selection);
                visibleSelectableSubtables.forEach((r) => (allShownSelected ? next.delete(r.id) : next.set(r.id, r)));
                setSelection(next);
              }}
              aria-label="Select all user subtables shown"
            />
            {selection.size ? `${selection.size} selected` : 'Select subtables'}
          </label>
          {selection.size > 0 && (
            <>
              <Button size="sm" variant="outline" icon={<Pause className="w-3.5 h-3.5" />} disabled={!!bulkBusy} onClick={() => void runBulk('pause')}>
                {bulkBusy?.action === 'pause' ? `Pausing ${bulkBusy.done}/${bulkBusy.total}…` : 'Pause recording'}
              </Button>
              <Button size="sm" variant="outline" icon={<Play className="w-3.5 h-3.5" />} disabled={!!bulkBusy} onClick={() => void runBulk('resume')}>
                {bulkBusy?.action === 'resume' ? `Starting ${bulkBusy.done}/${bulkBusy.total}…` : 'Start recording'}
              </Button>
              <Button size="sm" variant="ghost" disabled={!!bulkBusy} onClick={() => setSelection(new Map())}>
                Clear
              </Button>
            </>
          )}
        </div>
      )}

      {filtersActive ? (
        // ==================== MODE B: Backend Search & Filter Mode ====================
        catalogError ? (
          <ErrorBanner error={catalogError} subject="storage objects" onRetry={onRefresh} />
        ) : !catalogLoaded && catalogLoading ? (
          <div className="bg-white border border-[#CBD5E1] rounded-xl">
            <LoadingBlock label="Searching storage objects…" />
          </div>
        ) : items.length === 0 ? (
          <EmptyState dashed title="No storage object matches the filters">
            Change the search or clear the filters.
          </EmptyState>
        ) : (
          <div className={`bg-white border border-[#E3EAF3] rounded-xl overflow-hidden ${catalogLoading ? 'opacity-70' : ''}`} aria-busy={catalogLoading}>
            <div className="overflow-x-auto">
              <table className="fx-table">
                <thead>
                  <tr>
                    <th className="w-8" aria-label="Select" />
                    <th>Name</th>
                    <th>Type</th>
                    <th>Location</th>
                    <th className="text-right">Details</th>
                    <th>Status</th>
                    <th>Verified</th>
                    <th className="text-right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((obj) => {
                    const canSelect = writable && obj.object_type === 'subtable' && !isProtectedTarget(lifecycleTargetOf(obj.id));
                    const { dbLabel, stableLabel } = resolveBreadcrumb(obj);
                    const breadcrumb = dbLabel && stableLabel ? `${dbLabel} › ${stableLabel}` : dbLabel || obj.parent_name || '—';
                    const display = displayLabelOf(obj, obj.physical_name);
                    const differs = Boolean(obj.physical_name && obj.physical_name !== display);
                    return (
                      <tr
                        key={obj.id}
                        tabIndex={0}
                        data-selected={selectedObjectId === obj.id || (writable && selection.has(obj.id)) ? 'true' : undefined}
                        onClick={() => onSelectObject(obj.id)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' && e.target === e.currentTarget) onSelectObject(obj.id);
                        }}
                        className="cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#2A82E7] focus-visible:-outline-offset-2"
                      >
                        <td onClick={(e) => e.stopPropagation()}>
                          {canSelect && (
                            <input
                              type="checkbox"
                              checked={selection.has(obj.id)}
                              onChange={() => toggleSelect({ id: obj.id, physical_name: obj.physical_name, status: obj.status })}
                              aria-label={`Select ${obj.physical_name}`}
                            />
                          )}
                        </td>
                        <td className="max-w-[320px]">
                          <div className="flex items-center gap-2 min-w-0">
                            <StorageTypeIcon kind={obj.object_type} />
                            <span className="font-semibold text-[#111B37] truncate" title={display}>
                              {display}
                            </span>
                          </div>
                          {differs && (
                            <div className="font-mono text-[11px] text-[#657794] truncate pl-6" title={obj.physical_name}>
                              {obj.physical_name}
                            </div>
                          )}
                        </td>
                        <td className="whitespace-nowrap">{TYPE_LABEL[obj.object_type] || obj.object_type}</td>
                        <td className="max-w-[260px]">
                          <span className="block truncate text-[12px] text-[#334568]" title={breadcrumb}>
                            {breadcrumb}
                          </span>
                          {dbLabel && dbPhysicalByName.get(dbLabel) && dbPhysicalByName.get(dbLabel) !== dbLabel && (
                            <span
                              className="block truncate font-mono text-[10px] text-[#657794]"
                              title={dbPhysicalByName.get(dbLabel)}
                            >
                              {dbPhysicalByName.get(dbLabel)}
                            </span>
                          )}
                        </td>
                        <td className="text-right tabular-nums text-[12px] text-[#657794] whitespace-nowrap">
                          {obj.object_type === 'database'
                            ? (() => {
                                const dbMeta = databases.find((d) => d.physical_name === obj.physical_name);
                                const stCount = dbMeta?.stable_count;
                                const subCount = obj.subtable_count ?? dbMeta?.subtable_count ?? 0;
                                return stCount != null ? `${stCount} STables · ${subCount} subs` : `${subCount} subtables`;
                              })()
                            : obj.object_type === 'stable'
                              ? `${obj.column_count ?? 0} cols · ${obj.tag_count ?? 0} tags · ${obj.subtable_count ?? 0} subs`
                              : obj.binding_count != null
                                ? `${obj.binding_count} binding${obj.binding_count === 1 ? '' : 's'}`
                                : '—'}
                        </td>
                        <td className="whitespace-nowrap">
                          <StorageStatusBadge status={obj.status} />
                          {obj.recording_error && (
                            <span
                              className="ml-1.5 inline-flex items-center px-1.5 py-0.5 rounded bg-[#FEF2F2] border border-[#FAC6C9] text-[11px] font-semibold text-[#DB2028]"
                              title="The writer could not store some rows into this subtable"
                            >
                              Write errors
                            </span>
                          )}
                        </td>
                        <td className="text-[12px] text-[#657794]">
                          <TimeCell iso={obj.last_verified_at} />
                        </td>
                        <td className="text-right whitespace-nowrap" onClick={(e) => e.stopPropagation()}>
                          <div className="inline-flex items-center gap-1">
                            <Button
                              size="sm"
                              variant="ghost"
                              icon={<PanelRightOpen className="w-3.5 h-3.5" />}
                              onClick={() => onSelectObject(obj.id)}
                              title="Open in drawer"
                            >
                              Open in drawer
                            </Button>
                            <RowMenu items={menuItemsFor(obj)} label={`Actions for ${obj.physical_name}`} />
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="px-3 py-2.5 border-t border-[#E3EAF3] flex flex-wrap items-center justify-between gap-2 text-[12px] text-[#657794]">
              <span>
                {first.toLocaleString()}–{last.toLocaleString()} of {total.toLocaleString()}
              </span>
              {totalPages > 1 && (
                <div className="flex items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="outline"
                    aria-label="Previous page"
                    disabled={page <= 1}
                    onClick={() => setPage((p) => Math.max(1, p - 1))}
                  >
                    <ChevronLeft className="w-3.5 h-3.5" />
                  </Button>
                  <span className="px-1 tabular-nums">
                    Page {page} of {totalPages}
                  </span>
                  <Button
                    size="sm"
                    variant="outline"
                    aria-label="Next page"
                    disabled={page >= totalPages}
                    onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                  >
                    <ChevronRight className="w-3.5 h-3.5" />
                  </Button>
                </div>
              )}
            </div>
          </div>
        )
      ) : // ==================== MODE A: 3-Level Hierarchy Tree Mode ====================
      dbsError ? (
        <ErrorBanner error={dbsError} subject="TDengine databases" onRetry={onRefresh} />
      ) : !dbsLoaded && dbsLoading ? (
        <div className="bg-white border border-[#CBD5E1] rounded-xl">
          <LoadingBlock label="Loading storage hierarchy…" />
        </div>
      ) : databases.length === 0 ? (
        <EmptyState dashed title="No user databases yet">
          {writable ? 'Create a database for Managed recording or show system storage to inspect Operational History.' : 'Show system storage to inspect Operational History.'}
        </EmptyState>
      ) : (
        <div className="bg-white border border-[#E3EAF3] rounded-xl overflow-hidden">
          <div className="overflow-x-auto">
            <table className="fx-table">
              <thead>
                <tr>
                  <th className="w-8" aria-label="Select" />
                  <th>Hierarchy (Database › Supertable › Subtable)</th>
                  <th>Type</th>
                  <th>Schema / Policy</th>
                  <th className="text-right">Count / Bindings</th>
                  <th>Status / Recording</th>
                  <th className="text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {databases.map((db) => {
                  const dbObjId = db.object_id || `db:${db.physical_name}`;
                  const dbExpanded = expandedDbs.has(db.physical_name);
                  const dbLabel = db.is_system ? 'Operational History' : displayLabelOf(db, db.physical_name);
                  const dbDiffers = Boolean(db.physical_name && db.physical_name !== dbLabel);
                  const stBranch = stablesByDb[db.physical_name];
                  const visibleStables = visibleStablesForDb(db.physical_name);

                  return (
                    <React.Fragment key={dbObjId}>
                      {/* Level 0: Database */}
                      <tr
                        tabIndex={0}
                        data-selected={selectedObjectId === dbObjId ? 'true' : undefined}
                        onClick={() => onSelectObject(dbObjId)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' && e.target === e.currentTarget) onSelectObject(dbObjId);
                        }}
                        className="bg-[#F8FAFC]/80 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#2A82E7] focus-visible:-outline-offset-2"
                      >
                        <td />
                        <td className="max-w-[380px]">
                          <div className="flex items-center gap-2 min-w-0">
                            <button
                              type="button"
                              aria-expanded={dbExpanded}
                              aria-label={dbExpanded ? `Collapse ${dbLabel}` : `Expand ${dbLabel}`}
                              onClick={(e) => {
                                e.stopPropagation();
                                toggleDb(db.physical_name);
                              }}
                              className="p-1 rounded-md text-[#657794] hover:text-[#111B37] hover:bg-[#E3EAF3] shrink-0"
                            >
                              {dbExpanded ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                            </button>
                            <StorageTypeIcon kind="database" />
                            <div className="min-w-0">
                              <div className="font-bold text-[#111B37] truncate" title={dbLabel}>
                                {dbLabel}
                              </div>
                              {dbDiffers && (
                                <div className="font-mono text-[11px] text-[#657794] truncate" title={db.physical_name}>
                                  {db.physical_name}
                                </div>
                              )}
                            </div>
                          </div>
                        </td>
                        <td className="whitespace-nowrap text-[12px] font-semibold text-[#334568]">
                          {db.is_system ? 'System · Read-only' : 'User database'}
                        </td>
                        <td className="text-[12px] text-[#657794] whitespace-nowrap font-mono">
                          KEEP {formatRetention(db.keep, db.retention_days)} · {db.precision || 'us'}
                        </td>
                        <td className="text-right tabular-nums text-[12px] text-[#334568] whitespace-nowrap">
                          {db.stable_count ?? '—'} {db.stable_count === 1 ? 'supertable' : 'supertables'} · {db.subtable_count?.toLocaleString() ?? '—'} {db.subtable_count === 1 ? 'subtable' : 'subtables'}
                        </td>
                        <td className="whitespace-nowrap">
                          <StorageStatusBadge status={db.status} />
                        </td>
                        <td className="text-right whitespace-nowrap" onClick={(e) => e.stopPropagation()}>
                          <div className="inline-flex items-center gap-1">
                            {writable && (
                              <Button
                                size="sm"
                                variant="ghost"
                                icon={<Plus className="w-3.5 h-3.5" />}
                                onClick={() =>
                                  navigate(`/historian/storage/create?kind=stable&database=${encodeURIComponent(db.physical_name)}`, {
                                    state: { from },
                                  })
                                }
                              >
                                Supertable
                              </Button>
                            )}
                            <RowMenu
                              items={menuItemsFor({
                                id: dbObjId,
                                object_type: 'database',
                                physical_name: db.physical_name,
                                status: db.status,
                              })}
                              label={`Actions for ${db.physical_name}`}
                            />
                          </div>
                        </td>
                      </tr>

                      {/* Level 1: Supertables under expanded Database */}
                      {dbExpanded && stBranch?.loading && visibleStables.length === 0 && (
                        <tr>
                          <td colSpan={7} className="pl-10 py-3 text-[12px] text-[#657794]">
                            <span className="inline-flex items-center gap-2">
                              <Loader2 className="w-3.5 h-3.5 animate-spin" /> Loading supertables in {dbLabel}…
                            </span>
                          </td>
                        </tr>
                      )}
                      {dbExpanded && stBranch?.error != null && (
                        <tr>
                          <td colSpan={7} className="pl-10 py-2">
                            <ErrorBanner
                              error={stBranch.error}
                              subject={`supertables in ${dbLabel}`}
                              onRetry={() => void loadStablesForDb(db.physical_name, showSystemObjects)}
                            />
                          </td>
                        </tr>
                      )}
                      {dbExpanded && !stBranch?.loading && !stBranch?.error && visibleStables.length === 0 && (
                        <tr>
                          <td colSpan={7} className="pl-10 py-3 text-[12px] text-[#657794]">
                            No {showSystemObjects ? '' : 'user '}supertables in this database.
                          </td>
                        </tr>
                      )}

                      {dbExpanded &&
                        visibleStables.map((st) => {
                          const stObjId = canonicalStableId(st);
                          const stKey = `${db.physical_name}.${st.physical_name}`;
                          const stExpanded = expandedStables.has(stKey);
                          const stLabel = displayLabelOf(st, st.physical_name);
                          const stDiffers = Boolean(st.physical_name && st.physical_name !== stLabel);
                          const isSys = Boolean(st.is_system) || isSystemStorageName(st.physical_name);
                          const subBranch = subtablesByStable[stKey];
                          const subItems = subBranch?.items || [];
                          const totalSubs = subBranch ? subBranch.total : (st.subtable_count ?? 0);
                          const remaining = Math.max(0, totalSubs - subItems.length);

                          return (
                            <React.Fragment key={stObjId}>
                              <tr
                                tabIndex={0}
                                data-selected={selectedObjectId === stObjId ? 'true' : undefined}
                                onClick={() => onSelectObject(stObjId)}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter' && e.target === e.currentTarget) onSelectObject(stObjId);
                                }}
                                className="cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#2A82E7] focus-visible:-outline-offset-2"
                              >
                                <td />
                                <td className="max-w-[380px] pl-7">
                                  <div className="flex items-center gap-2 min-w-0 border-l-2 border-[#E3EAF3] pl-2.5">
                                    <button
                                      type="button"
                                      aria-expanded={stExpanded}
                                      aria-label={stExpanded ? `Collapse ${stLabel}` : `Expand ${stLabel}`}
                                      onClick={(e) => {
                                        e.stopPropagation();
                                        toggleStable(db.physical_name, st.physical_name);
                                      }}
                                      className="p-1 rounded-md text-[#657794] hover:text-[#111B37] hover:bg-[#E3EAF3] shrink-0"
                                    >
                                      {stBranch?.loading && stExpanded ? (
                                        <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                      ) : stExpanded ? (
                                        <ChevronDown className="w-3.5 h-3.5" />
                                      ) : (
                                        <ChevronRight className="w-3.5 h-3.5" />
                                      )}
                                    </button>
                                    <StorageTypeIcon kind="stable" />
                                    <div className="min-w-0 flex-1">
                                      <div className="flex items-center gap-1.5 min-w-0">
                                        <span className="font-semibold text-[#111B37] truncate" title={stLabel}>
                                          {stLabel}
                                        </span>
                                        {isSys && (
                                          <span className="px-1.5 py-0.5 bg-[#F1F5F9] text-[#64748B] text-[10px] font-bold rounded inline-flex items-center gap-0.5 shrink-0">
                                            <Shield className="w-2.5 h-2.5" /> System
                                          </span>
                                        )}
                                      </div>
                                      {stDiffers && (
                                        <div className="font-mono text-[11px] text-[#657794] truncate" title={st.physical_name}>
                                          {st.physical_name}
                                        </div>
                                      )}
                                    </div>
                                  </div>
                                </td>
                                <td className="whitespace-nowrap text-[12px] text-[#334568]">Supertable</td>
                                <td className="text-[12px] text-[#657794] whitespace-nowrap">
                                  {st.columns?.length ?? 0} cols · {st.tags?.length ?? 0} tags
                                </td>
                                <td className="text-right tabular-nums text-[12px] text-[#334568] whitespace-nowrap">
                                  {(st.subtable_count ?? 0).toLocaleString()} subtable{(st.subtable_count ?? 0) === 1 ? '' : 's'}
                                </td>
                                <td className="whitespace-nowrap">
                                  <StorageStatusBadge status={st.status} />
                                </td>
                                <td className="text-right whitespace-nowrap">
                                  <RowMenu
                                    items={menuItemsFor({
                                      id: stObjId,
                                      object_type: 'stable',
                                      physical_name: st.physical_name,
                                      status: st.status,
                                    })}
                                    label={`Actions for ${st.physical_name}`}
                                  />
                                </td>
                              </tr>

                              {/* Level 2: Subtables under expanded Supertable */}
                              {stExpanded && (!subBranch || subBranch.loading) && subItems.length === 0 && (
                                <tr>
                                  <td colSpan={7} className="pl-16 py-2.5 text-[12px] text-[#657794]">
                                    <span className="inline-flex items-center gap-2">
                                      <Loader2 className="w-3.5 h-3.5 animate-spin" /> Loading subtables for {stLabel}…
                                    </span>
                                  </td>
                                </tr>
                              )}
                              {stExpanded && subBranch?.error != null && (
                                <tr>
                                  <td colSpan={7} className="pl-16 py-2">
                                    <ErrorBanner
                                      error={subBranch.error}
                                      subject={`subtables for ${stLabel}`}
                                      onRetry={() => void loadSubtablesForStable(db.physical_name, st.physical_name)}
                                    />
                                  </td>
                                </tr>
                              )}
                              {stExpanded && Boolean(subBranch) && !subBranch.loading && !subBranch.error && subItems.length === 0 && (
                                <tr>
                                  <td colSpan={7} className="pl-16 py-2.5 text-[12px] text-[#657794]">
                                    No subtables in this supertable.
                                  </td>
                                </tr>
                              )}

                              {stExpanded &&
                                subItems.map((sub) => {
                                  const subObjId = canonicalSubtableId(sub);
                                  const canSelect = writable && !sub.is_system && !isProtectedTarget(lifecycleTargetOf(subObjId));
                                  const subLabel = displayLabelOf(sub, sub.physical_name);
                                  const subDiffers = Boolean(sub.physical_name && sub.physical_name !== subLabel);
                                  const bindCount = sub.binding_count ?? sub.bindings?.length ?? 0;
                                  const failedCount = Number(sub.recording?.failed || 0);
                                  return (
                                    <tr
                                      key={subObjId}
                                      tabIndex={0}
                                      data-selected={selectedObjectId === subObjId || (writable && selection.has(subObjId)) ? 'true' : undefined}
                                      onClick={() => onSelectObject(subObjId)}
                                      onKeyDown={(e) => {
                                        if (e.key === 'Enter' && e.target === e.currentTarget) onSelectObject(subObjId);
                                      }}
                                      className="cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-[#2A82E7] focus-visible:-outline-offset-2"
                                    >
                                      <td onClick={(e) => e.stopPropagation()}>
                                        {canSelect && (
                                          <input
                                            type="checkbox"
                                            checked={selection.has(subObjId)}
                                            onChange={() =>
                                              toggleSelect({
                                                id: subObjId,
                                                physical_name: sub.physical_name,
                                                status: sub.status,
                                              })
                                            }
                                            aria-label={`Select ${sub.physical_name}`}
                                          />
                                        )}
                                      </td>
                                      <td className="max-w-[380px] pl-14">
                                        <div className="flex items-center gap-2 min-w-0 border-l-2 border-[#E3EAF3] pl-2.5">
                                          <StorageTypeIcon kind="subtable" className="w-3.5 h-3.5" />
                                          <div className="min-w-0">
                                            <div className="font-semibold text-[#111B37] truncate" title={subLabel}>
                                              {subLabel}
                                            </div>
                                            {subDiffers && (
                                              <div className="font-mono text-[11px] text-[#657794] truncate" title={sub.physical_name}>
                                                {sub.physical_name}
                                              </div>
                                            )}
                                          </div>
                                        </div>
                                      </td>
                                      <td className="whitespace-nowrap text-[12px] text-[#657794]">Subtable</td>
                                      <td className="text-[12px] text-[#657794] whitespace-nowrap">
                                        {recordingText(sub) || '—'}
                                      </td>
                                      <td className="text-right tabular-nums text-[12px] text-[#334568] whitespace-nowrap">
                                        {bindCount} binding{bindCount === 1 ? '' : 's'}
                                      </td>
                                      <td className="whitespace-nowrap">
                                        <StorageStatusBadge status={sub.status} />
                                        {failedCount > 0 && (
                                          <span className="ml-1.5 text-[11px] font-semibold text-[#DB2028]">Write errors</span>
                                        )}
                                      </td>
                                      <td className="text-right whitespace-nowrap">
                                        <RowMenu
                                          items={menuItemsFor({
                                            id: subObjId,
                                            object_type: 'subtable',
                                            physical_name: sub.physical_name,
                                            status: sub.status,
                                          })}
                                          label={`Actions for ${sub.physical_name}`}
                                        />
                                      </td>
                                    </tr>
                                  );
                                })}

                              {stExpanded && subBranch?.nextCursor && remaining > 0 && (
                                <tr>
                                  <td />
                                  <td colSpan={6} className="pl-14 py-2">
                                    <Button
                                      size="sm"
                                      variant="outline"
                                      disabled={subBranch.loadingMore}
                                      icon={subBranch.loadingMore ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : undefined}
                                      onClick={() => void loadSubtablesForStable(db.physical_name, st.physical_name, subBranch.nextCursor)}
                                    >
                                      Load more subtables (remaining {remaining.toLocaleString()})…
                                    </Button>
                                  </td>
                                </tr>
                              )}
                            </React.Fragment>
                          );
                        })}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {writable && lifecycle && (
        <StorageLifecycleDialog
          target={lifecycle}
          onClose={() => setLifecycle(null)}
          onDone={(msg) => {
            setLifecycle(null);
            onNotice(msg, 'success');
            onRefresh();
          }}
        />
      )}
    </div>
  );
};
