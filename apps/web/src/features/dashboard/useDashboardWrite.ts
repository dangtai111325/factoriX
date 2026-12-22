import { useAuth } from '../auth/context/AuthProvider';
import { canWriteDashboard } from './access';

export function useDashboardWrite(remote = false, kiosk = false): boolean {
  const { state } = useAuth();
  return canWriteDashboard(state.user?.permissions, remote, kiosk);
}
