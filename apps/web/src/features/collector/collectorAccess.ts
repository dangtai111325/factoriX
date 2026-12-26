/** UI affordances mirror the canonical route ACL and installation capabilities. */
export function collectorAccess(
  permissions: readonly string[] | null | undefined,
  capabilities: { can_collect_ot: boolean; can_permanent_delete?: boolean },
) {
  const has = (permission: string) => permissions?.includes(permission) === true;
  const canRead = has('metadata.read');
  const canConfigure = canRead && capabilities.can_collect_ot && has('config.write');
  const canOperate = canRead && capabilities.can_collect_ot && has('connections.operate');
  return {
    canRead,
    canConfigure,
    canOperate,
    canDelete: canConfigure && capabilities.can_permanent_delete === true,
  };
}
