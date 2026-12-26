/** Resource administration follows account permissions and installation ownership. */
export function structureAccess(
  permissions: readonly string[] | null | undefined,
  capabilities: {
    can_manage_local_resources: boolean;
    can_manage_enterprise_resources: boolean;
    can_collect_ot: boolean;
    can_manage_fleet: boolean;
    can_permanent_delete?: boolean;
  },
) {
  const has = (permission: string) => permissions?.includes(permission) === true;
  const canRead = has('metadata.read');
  const canConfigure = canRead && has('config.write') &&
    (capabilities.can_manage_local_resources || capabilities.can_manage_enterprise_resources);
  return {
    canRead,
    canConfigure,
    canDelete: canConfigure && capabilities.can_permanent_delete === true,
    canImport: canConfigure && capabilities.can_manage_local_resources && capabilities.can_collect_ot,
    canAddData: canRead && has('config.write') && capabilities.can_collect_ot,
    canAttachEdge: canRead && has('fleet.write') && capabilities.can_manage_fleet,
  };
}
