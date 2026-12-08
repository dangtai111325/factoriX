import React from 'react';
import {
  Box,
  Building2,
  CircleDot,
  Cog,
  Crosshair,
  Factory,
  Gauge,
  Grid2x2,
  Hexagon,
  Layers,
  LayoutGrid,
  LucideIcon,
  MapPin,
  Package,
  SlidersHorizontal,
  Shapes,
  Square,
  Warehouse,
  Workflow,
  Zap,
} from 'lucide-react';

/**
 * Monochrome icon per resource type. Every type gets its own glyph, drawn with `currentColor` only,
 * so a tree row, a card or a graph node tints it through its text colour and nothing else.
 *
 * The mapping follows what the resource means, not the industry it is used in:
 *  - enterprise / site / plant / area / zone / cell -> the containment ladder of a factory
 *  - workshop / line -> a working hall and the production line running through it
 *  - utility_system / functional_position -> a supply point and a measured location
 *  - machine -> a driven machine, sensor -> a reading device, physical_asset -> a tagged unit
 */
const ICON_BY_TYPE: Record<string, LucideIcon> = {
  enterprise: Building2,
  site: MapPin,
  plant: Factory,
  area: LayoutGrid,
  zone: Square,
  workshop: Warehouse,
  line: Workflow,
  cell: Grid2x2,
  utility_system: Zap,
  functional_position: Crosshair,
  machine: Cog,
  sensor: Gauge,
  physical_asset: Box,
};

/**
 * Neutral fallback for keys the app does not know (a tenant's own types): an icon is always drawn,
 * so a custom type never leaves a blank slot in a tree, a card or the graph.
 */
export const DEFAULT_RESOURCE_ICON: LucideIcon = Shapes;

/**
 * Extra glyphs reserved for tenant-defined types. The key is hashed onto this list, so the same
 * custom type always keeps the same icon between renders, pages and sessions.
 */
const CUSTOM_TYPE_ICONS: LucideIcon[] = [Shapes, Hexagon, Layers, Package, SlidersHorizontal, CircleDot];

function hashKey(value: string): number {
  let hash = 0;
  for (let i = 0; i < value.length; i += 1) {
    hash = (hash * 31 + value.charCodeAt(i)) | 0;
  }
  return Math.abs(hash);
}

export function resourceTypeIcon(type: string | undefined): LucideIcon {
  const key = (type || '').toLowerCase().trim();
  if (!key) return DEFAULT_RESOURCE_ICON;
  const known = ICON_BY_TYPE[key];
  if (known) return known;
  return CUSTOM_TYPE_ICONS[hashKey(key) % CUSTOM_TYPE_ICONS.length];
}

/** Human label for a resource type key ("utility_system" -> "Utility system"). */
export function resourceTypeLabel(type: string | undefined): string {
  const key = (type || '').replace(/_/g, ' ').trim();
  if (!key) return 'Resource';
  return key.charAt(0).toUpperCase() + key.slice(1);
}

interface ResourceTypeIconProps {
  type: string | undefined;
  className?: string;
  /** Pixel size; defaults to 16. */
  size?: number;
}

export const ResourceTypeIcon: React.FC<ResourceTypeIconProps> = ({ type, className = '', size = 16 }) => {
  const Icon = resourceTypeIcon(type);
  return (
    <Icon
      aria-hidden="true"
      width={size}
      height={size}
      strokeWidth={1.75}
      className={`shrink-0 ${className}`}
    />
  );
};
