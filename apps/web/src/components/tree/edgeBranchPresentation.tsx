import React from 'react';
import type { ResourceNode } from '../../types';

interface OriginResource {
  id: string;
  parentId?: string | null;
  parent_id?: string | null;
  originInstallationId?: string | null;
  origin_installation_id?: string | null;
  edgeLabel?: string | null;
  edge_label?: string | null;
  originLabel?: string | null;
  origin_label?: string | null;
  mirrored?: boolean;
  readOnly?: boolean;
  read_only?: boolean;
  isMountRoot?: boolean;
  is_mount_root?: boolean;
}

interface BranchColors {
  accent: string;
  background: string;
  selectedBackground: string;
  label: string;
}

export interface EdgeBranchPresentation {
  originId: string;
  label: string;
  colors: BranchColors;
  isRoot: boolean;
}

// These palettes use pale row backgrounds, dark labels, and independently readable accents.
const PALETTE: BranchColors[] = [
  { accent: '#1D4ED8', background: '#EFF6FF', selectedBackground: '#DBEAFE', label: '#1E3A8A' },
  { accent: '#C2410C', background: '#FFF7ED', selectedBackground: '#FFEDD5', label: '#7C2D12' },
  { accent: '#0F766E', background: '#F0FDFA', selectedBackground: '#CCFBF1', label: '#134E4A' },
  { accent: '#7C3AED', background: '#F5F3FF', selectedBackground: '#EDE9FE', label: '#4C1D95' },
  { accent: '#BE185D', background: '#FDF2F8', selectedBackground: '#FCE7F3', label: '#831843' },
  { accent: '#0E7490', background: '#ECFEFF', selectedBackground: '#CFFAFE', label: '#164E63' },
  { accent: '#15803D', background: '#F0FDF4', selectedBackground: '#DCFCE7', label: '#14532D' },
  { accent: '#A16207', background: '#FFFBEB', selectedBackground: '#FEF3C7', label: '#713F12' },
  { accent: '#4338CA', background: '#EEF2FF', selectedBackground: '#E0E7FF', label: '#312E81' },
  { accent: '#A21CAF', background: '#FDF4FF', selectedBackground: '#FAE8FF', label: '#701A75' },
  { accent: '#B91C1C', background: '#FEF2F2', selectedBackground: '#FEE2E2', label: '#7F1D1D' },
  { accent: '#4D7C0F', background: '#F7FEE7', selectedBackground: '#ECFCCB', label: '#365314' },
];

function originId(resource: OriginResource): string | undefined {
  if (resource.mirrored === false && !resource.readOnly && !resource.read_only) return undefined;
  return (resource.origin_installation_id || resource.originInstallationId)?.trim() || undefined;
}

function isMirror(resource: OriginResource): boolean {
  return Boolean(resource.mirrored || resource.readOnly || resource.read_only);
}

/** Stable assignment from sorted origin IDs ensures the first two branches are blue and orange. */
function assignColors(ids: string[]): Map<string, BranchColors> {
  return new Map(ids.map((id, index) => {
    if (index < PALETTE.length) return [id, PALETTE[index]];
    const hue = (((index - PALETTE.length) * 137.507764 + 22.5) % 360).toFixed(6);
    return [id, {
      accent: `hsl(${hue} 65% 32%)`,
      background: `hsl(${hue} 68% 96%)`,
      selectedBackground: `hsl(${hue} 65% 88%)`,
      label: `hsl(${hue} 65% 23%)`,
    }];
  }));
}

/** Derive origin from the server's installation ID, or a verified mirrored ancestor via parent ID. */
export function edgeBranchPresentation(resources: readonly OriginResource[], center: boolean): Map<string, EdgeBranchPresentation> {
  const result = new Map<string, EdgeBranchPresentation>();
  if (!center) return result;

  const byId = new Map<string, OriginResource>();
  for (const resource of resources) {
    const existing = byId.get(resource.id);
    // A second projection of the same resource may carry origin metadata absent from the first.
    if (!existing || (originId(resource) && !originId(existing))) byId.set(resource.id, resource);
  }
  const originById = new Map<string, string | undefined>();
  const visiting = new Set<string>();
  const parentId = (resource: OriginResource) => resource.parentId ?? resource.parent_id ?? undefined;
  const findOrigin = (id: string): string | undefined => {
    if (originById.has(id)) return originById.get(id);
    const resource = byId.get(id);
    if (!resource || visiting.has(id)) return undefined;
    visiting.add(id);
    const parent = parentId(resource);
    const origin = originId(resource) || (isMirror(resource) && parent ? findOrigin(parent) : undefined);
    visiting.delete(id);
    originById.set(id, origin);
    return origin;
  };

  const labels = new Map<string, Set<string>>();
  for (const resource of resources) {
    const origin = findOrigin(resource.id);
    if (!origin || (originId(resource) && originId(resource) !== origin)) continue;
    const options = labels.get(origin) || new Set<string>();
    const label = (resource.edge_label || resource.edgeLabel || resource.origin_label || resource.originLabel)?.trim();
    if (label) options.add(label);
    labels.set(origin, options);
  }
  const ids = [...labels.keys()].sort();
  const colors = assignColors(ids);
  const names = new Map(ids.map((id) => [id, [...labels.get(id)!].sort()[0] || `Edge ${id.slice(0, 8)}`]));
  const sameNames = new Map<string, number>();
  for (const name of names.values()) sameNames.set(name, (sameNames.get(name) || 0) + 1);
  for (const resource of byId.values()) {
    const origin = findOrigin(resource.id);
    if (!origin) continue;
    const parent = parentId(resource);
    const label = names.get(origin)!;
    const prefix = origin.slice(0, 8);
    const identity = ids.some((id) => id !== origin && id.startsWith(prefix)) ? origin : prefix;
    result.set(resource.id, {
      originId: origin,
      label: (sameNames.get(label) || 0) > 1 ? `${label} · ${identity}` : label,
      colors: colors.get(origin)!,
      isRoot: Boolean(resource.is_mount_root || resource.isMountRoot || !parent || findOrigin(parent) !== origin),
    });
  }
  return result;
}

/** One straight accent for the entire mounted subtree, with no repeating rounded row borders. */
export function edgeBranchContainerStyle(branch: EdgeBranchPresentation | undefined): React.CSSProperties {
  return branch?.isRoot ? {
    backgroundColor: branch.colors.background,
    borderInlineStart: `3px solid ${branch.colors.accent}`,
  } : {};
}

/** Selected fill remains distinct while branch rows share a continuous rectangular background. */
export function edgeBranchRowStyle(branch: EdgeBranchPresentation | undefined, selected = false): React.CSSProperties {
  return branch ? {
    backgroundColor: selected ? branch.colors.selectedBackground : branch.colors.background,
    borderRadius: 0,
  } : {};
}

/** A picker may contain only a subset of the displayed origin's resources. */
export function visibleEdgeBranch(
  branch: EdgeBranchPresentation | undefined,
  parentVisible: boolean,
): EdgeBranchPresentation | undefined {
  return branch && !branch.isRoot && !parentVisible ? { ...branch, isRoot: true } : branch;
}

/** Keep authoritative mount type keys during the initial catalog load, including custom types. */
export function mountedResourceType(typeKey: string): ResourceNode['type'] {
  return (typeKey || '').trim().toLowerCase() as ResourceNode['type'];
}

export function EdgeBranchBadge({ branch }: { branch: EdgeBranchPresentation }) {
  return (
    <span
      className="inline-flex max-w-full w-fit rounded px-1.5 py-0.5 text-[10px] leading-tight font-semibold [overflow-wrap:anywhere]"
      style={{ color: branch.colors.label, backgroundColor: branch.colors.selectedBackground }}
      title={`Origin Edge: ${branch.label}`}
    >
      {branch.label}
    </span>
  );
}
