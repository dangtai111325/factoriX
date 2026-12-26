import { storageObjectPath } from '../../lib/storageRoutes';
import React, { useEffect, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { Activity, Edit, ExternalLink, Plus, Settings2 } from 'lucide-react';
import { Button } from '../../components/common/Button';
import { Tabs } from '../../components/common/Tabs';
import type { TDStable, TDSubtable } from '../../lib/storagePhysicalApi';
import { ErrorBanner, LoadingBlock, SideDrawer } from '../historian/hsUi';
import { StorageLifecycleDialog, LifecycleTarget, isProtectedTarget, lifecycleTargetOf } from './StorageLifecycleDialog';
import {
  BindingsList,
  ColumnsTable,
  DdlBlock,
  KIND_LABEL,
  PropGrid,
  StorageObjectData,
  StorageTypeIcon,
  TagsTable,
  displayLabelOf,
  historianLinkFor,
  kindOfId,
  propItems,
} from './objectViews';

interface StorageObjectDrawerProps {
  writable: boolean;
  /** Canonical id: db:<name> | stable:<db>.<name> | subtable:<db>.<name>. */
  objectId: string;
  object: StorageObjectData | null;
  error?: unknown;
  onRetry?: () => void;
  onClose: () => void;
  onRefresh?: () => void;
  onNotice?: (message: string) => void;
}

type DrawerTab = 'overview' | 'columns' | 'bindings' | 'ddl';

/** Object details in the shared side drawer (under the top bar, Esc closes) — Connections drawer pattern. */
export const StorageObjectDrawer: React.FC<StorageObjectDrawerProps> = ({ writable, objectId, object, error, onRetry, onClose, onRefresh, onNotice }) => {
  const navigate = useNavigate();
  const location = useLocation();
  const from = `${location.pathname}${location.search}`;
  const [tab, setTab] = useState<DrawerTab>('overview');
  const [lifecycle, setLifecycle] = useState<LifecycleTarget | null>(null);
  useEffect(() => {
    if (!writable) setLifecycle(null);
  }, [writable]);
  useEffect(() => setTab('overview'), [objectId]);

  const kind = object?.object_type || kindOfId(objectId);
  const target = lifecycleTargetOf(objectId, object?.status);
  const locked = isProtectedTarget(target);
  const ref = objectId.replace(/^(db|stable|subtable):/, '');
  const physicalName = object?.physical_name || target.name;
  const displayName = displayLabelOf(object, physicalName);
  const stableObj = kind === 'stable' && object ? (object as unknown as TDStable) : null;
  const subObj = kind === 'subtable' && object ? (object as unknown as TDSubtable) : null;

  const tabs = [
    { id: 'overview', label: 'Overview' },
    ...(stableObj || subObj ? [{ id: 'columns', label: stableObj ? 'Columns & Tags' : 'Tags' }] : []),
    ...(subObj ? [{ id: 'bindings', label: 'Bindings', count: subObj.bindings?.length ?? 0 }] : []),
    { id: 'ddl', label: 'DDL' },
  ];

  return (
    <>
      <SideDrawer
        open
        onClose={onClose}
        ariaLabel={`${KIND_LABEL[kind]} ${displayName}`}
        eyebrow={
          <>
            <StorageTypeIcon kind={kind} />
            <span className="text-[10px] px-2 py-0.5 rounded bg-[#EFF6FF] text-[#134074] font-bold whitespace-nowrap">{KIND_LABEL[kind]}</span>
            {locked && <span className="text-[10px] px-2 py-0.5 rounded bg-[#F1F5FA] text-[#657794] font-bold whitespace-nowrap">System · read-only</span>}
          </>
        }
        title={<span className="break-words">{displayName}</span>}
        subtitle={
          <div className="flex flex-wrap items-center gap-1.5 mt-0.5">
            <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-[#EEF2F6] text-[#334568] break-all" title={physicalName}>
              {physicalName}
            </span>
            {object && 'database_name' in object && kind !== 'database' && (
              <span className="text-[11px] text-[#657794] break-all">
                in <span className="font-mono">{(object as TDStable).database_name}</span>
                {subObj?.stable_name ? (
                  <>
                    {' / '}
                    <span className="font-mono">{subObj.stable_name}</span>
                  </>
                ) : null}
              </span>
            )}
          </div>
        }
        actions={
          <>
            <Button size="sm" variant="outline" icon={<ExternalLink className="w-3.5 h-3.5" />} onClick={() => navigate(storageObjectPath(objectId), { state: { from } })}>
              Open page
            </Button>
            {writable && !locked && (
              <Button size="sm" variant="outline" icon={<Edit className="w-3.5 h-3.5" />} onClick={() => navigate(`/historian/storage/edit/${encodeURIComponent(objectId)}`, { state: { from } })}>
                Edit
              </Button>
            )}
            {writable && !locked && kind !== 'database' && (
              <Button size="sm" variant="outline" icon={<Settings2 className="w-3.5 h-3.5" />} onClick={() => setLifecycle(target)}>
                Manage…
              </Button>
            )}
            {kind === 'subtable' && (
              <Button size="sm" variant="primary" icon={<Activity className="w-3.5 h-3.5" />} onClick={() => navigate(historianLinkFor(objectId))}>
                Open in Historian
              </Button>
            )}
            {writable && kind === 'stable' && !locked && (
              <Button size="sm" variant="primary" icon={<Plus className="w-3.5 h-3.5" />} onClick={() => navigate(`/historian/storage/create?kind=subtable&stable=${encodeURIComponent(ref)}`, { state: { from } })}>
                Create subtable
              </Button>
            )}
            {writable && kind === 'database' && (
              <Button size="sm" variant="primary" icon={<Plus className="w-3.5 h-3.5" />} onClick={() => navigate(`/historian/storage/create?kind=stable&database=${encodeURIComponent(physicalName)}`, { state: { from } })}>
                Create supertable
              </Button>
            )}
          </>
        }
      >
        {error ? (
          <div className="p-4">
            <ErrorBanner error={error} subject={displayName} onRetry={onRetry} />
          </div>
        ) : !object ? (
          <LoadingBlock label={`Loading ${displayName}…`} />
        ) : (
          <div className="p-4 space-y-4">
            <Tabs tabs={tabs} activeTab={tab} onChange={(id) => setTab(id as DrawerTab)} />
            {tab === 'overview' && (
              <div className="space-y-3">
                <PropGrid items={propItems(object)} />
                {object.description && <p className="text-[12px] text-[#334568] whitespace-pre-wrap">{object.description}</p>}
              </div>
            )}
            {tab === 'columns' && stableObj && (
              <div className="space-y-4">
                <section className="space-y-2">
                  <h3 className="text-[12px] font-bold text-[#111B37]">Columns ({stableObj.columns?.length || 0})</h3>
                  <ColumnsTable stable={stableObj} />
                </section>
                <section className="space-y-2">
                  <h3 className="text-[12px] font-bold text-[#111B37]">Tags ({stableObj.tags?.length || 0})</h3>
                  <TagsTable tags={stableObj.tags || []} />
                </section>
              </div>
            )}
            {tab === 'columns' && subObj && <TagsTable tags={subObj.tag_values || []} withValues />}
            {tab === 'bindings' && subObj && <BindingsList subtable={subObj} writable={writable} />}
            {tab === 'ddl' && <DdlBlock obj={object} />}
          </div>
        )}
      </SideDrawer>
      {writable && lifecycle && (
        <StorageLifecycleDialog
          target={lifecycle}
          onClose={() => setLifecycle(null)}
          onDone={(msg) => {
            setLifecycle(null);
            onNotice?.(msg);
            if (msg.startsWith('Deleted')) onClose();
            onRefresh?.();
          }}
        />
      )}
    </>
  );
};
