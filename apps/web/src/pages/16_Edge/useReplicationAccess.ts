import { useAuth } from '../../features/auth';
import { replicationAccess } from './replicationAccess';

export function useReplicationAccess() {
  const { state } = useAuth();
  return replicationAccess(state.status === 'authenticated' ? state.user.permissions : undefined);
}
