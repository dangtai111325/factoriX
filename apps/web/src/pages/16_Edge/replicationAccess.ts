/** Match the fleet, synchronization and installation API permission groups independently. */
export function replicationAccess(permissions: readonly string[] | undefined) {
  return {
    manageFleet: permissions?.includes('fleet.write') === true,
    manageSync: permissions?.includes('sync.write') === true,
    rename: permissions?.includes('admin.system') === true,
  };
}
