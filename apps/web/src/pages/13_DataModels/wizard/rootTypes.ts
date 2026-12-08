/**
 * Root levels of the tenant's resource hierarchy, used as the default "skipped" context levels of "Map all".
 *
 * Nothing is hardcoded: the resource-type catalog (the same endpoint the resource dialog reads) says which
 * types contain which, so a type that no other type lists as a recommended child is a root level — whatever
 * the tenant calls its top levels. When the catalog cannot be read the caller falls back to the two topmost
 * levels of the resource path.
 */
import { useEffect, useState } from 'react';
import { api } from '../../../api/client';

interface ApiResourceType {
  key?: string;
  recommended_children?: unknown;
}

const childrenOf = (type: ApiResourceType): string[] =>
  Array.isArray(type.recommended_children) ? type.recommended_children.filter((key): key is string => typeof key === 'string') : [];

/** Lower-case type keys that sit at the top of the hierarchy, plus whether the lookup finished. */
export function useRootTypeKeys(): { rootKeys: Set<string>; ready: boolean } {
  const [rootKeys, setRootKeys] = useState<Set<string>>(new Set());
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let alive = true;
    api<{ items?: ApiResourceType[] }>('/api/v1/resource-types')
      .then((res) => {
        if (!alive) return;
        const types = (res?.items || []).filter((type) => typeof type.key === 'string' && type.key);
        const childKeys = new Set<string>();
        types.forEach((type) => childrenOf(type).forEach((key) => childKeys.add(key.toLowerCase())));
        const roots = types.map((type) => String(type.key).toLowerCase()).filter((key) => !childKeys.has(key));
        setRootKeys(new Set(roots));
      })
      .catch(() => undefined) // no catalog: the caller falls back to the two topmost levels
      .finally(() => {
        if (alive) setReady(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  return { rootKeys, ready };
}
