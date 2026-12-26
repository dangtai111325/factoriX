import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { useAuth } from '../auth/context/AuthProvider';
import { getInstallationStatusOrProfile, updateInstallationSettings } from './api';
import type {
  InstallationCapabilities,
  InstallationProfile,
  InstallationSettingsPatch,
} from './types';

const UNAVAILABLE_CAPABILITIES: InstallationCapabilities = {
  can_collect_ot: false,
  can_manage_local_resources: false,
  can_pair_as_edge: false,
  can_manage_fleet: false,
  can_manage_enterprise_resources: false,
  can_execute_owned_models: false,
  can_manage_local_storage: false,
  can_view_mirrors: false,
};

function isFullProfile(
  data: { initialized: boolean; setup_required: boolean } | InstallationProfile,
): data is InstallationProfile {
  return 'installation_id' in data && 'capabilities' in data;
}

interface InstallationContextValue {
  loading: boolean;
  initialized: boolean;
  setupRequired: boolean;
  profile: InstallationProfile | null;
  capabilities: InstallationCapabilities;
  refresh: () => Promise<void>;
  saveSettings: (patch: InstallationSettingsPatch) => Promise<InstallationProfile>;
}

const InstallationContext = createContext<InstallationContextValue | null>(null);

export const InstallationProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { state: authState } = useAuth();
  const [loading, setLoading] = useState(true);
  const [initialized, setInitialized] = useState(true);
  const [setupRequired, setSetupRequired] = useState(false);
  const [profile, setProfile] = useState<InstallationProfile | null>(null);

  const refresh = useCallback(async () => {
    try {
      const data = await getInstallationStatusOrProfile();
      setInitialized(Boolean(data.initialized));
      setSetupRequired(Boolean(data.setup_required));
      if (isFullProfile(data)) {
        setProfile(data);
      } else {
        setProfile(null);
      }
    } catch {
      // Preserve safe non-blocking fallback if status check momentarily fails
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (authState.status === 'checking') return;
    void refresh();
  }, [authState.status, refresh]);

  const saveSettings = useCallback(async (patch: InstallationSettingsPatch) => {
    const updated = await updateInstallationSettings(patch);
    setProfile((previous) => ({ ...updated, release_version: updated.release_version ?? previous?.release_version }));
    setInitialized(true);
    setSetupRequired(false);
    return updated;
  }, []);

  const value = useMemo<InstallationContextValue>(() => ({
    loading,
    initialized,
    setupRequired,
    profile,
    capabilities: profile?.capabilities ?? UNAVAILABLE_CAPABILITIES,
    refresh,
    saveSettings,
  }), [loading, initialized, setupRequired, profile, refresh, saveSettings]);

  return (
    <InstallationContext.Provider value={value}>
      {children}
    </InstallationContext.Provider>
  );
};

export function useInstallation(): InstallationContextValue {
  const ctx = useContext(InstallationContext);
  if (!ctx) throw new Error('useInstallation must be used inside <InstallationProvider>');
  return ctx;
}
