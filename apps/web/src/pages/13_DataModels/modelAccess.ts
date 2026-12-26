/** Match model route permissions and installation capabilities. */
export function modelAccess(
  permissions: readonly string[] | null | undefined,
  capabilities: { can_execute_owned_models: boolean; can_permanent_delete?: boolean },
) {
  const has = (permission: string) => permissions?.includes(permission) === true;
  const canRead = has('metadata.read');
  const canConfigure = canRead && capabilities.can_execute_owned_models && has('models.write');
  const canOperate = canRead && capabilities.can_execute_owned_models && has('models.operate');
  return { canRead, canConfigure, canOperate, canArchive: canConfigure && has('admin.system'), canDelete: canConfigure && capabilities.can_permanent_delete === true };
}
