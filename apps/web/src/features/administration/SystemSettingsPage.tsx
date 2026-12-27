import { displayLocale, displayNumber, displayTimeZone } from '../../lib/displayFormat';
import { InlineNotice } from '../../components/common/InlineNotice';
import { FeaturePage } from '../../components/common/FeaturePage';
import { Pencil, Save } from 'lucide-react';
import { TextInput } from '../../components/common/FormControls';
import { BrowserTracePanel } from './BrowserTracePanel';
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { useInstallation } from '../installation';
import { useAuth } from '../auth';
import { adminError, hasPermission } from './adminApi';
import { useReportAccess } from '../reports/reportApi';

export function SystemSettingsPage() {
  const { state } = useAuth();
  const { profile, saveSettings } = useInstallation();
  const { info: reports } = useReportAccess();
  const [name, setName] = useState('');
  const [timezone, setTimezone] = useState('');
  const [version, setVersion] = useState<number | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const allowed = state.status === 'authenticated' && hasPermission(state.user, 'admin.system');
  if (!allowed) return <FeaturePage title="System Settings"><Card><InlineNotice className="my-2">System administration permission is required.</InlineNotice></Card></FeaturePage>;
  if (!profile) return <FeaturePage title="System Settings"><Card><InlineNotice tone="warning">Installation profile unavailable.</InlineNotice></Card></FeaturePage>;
  function edit() { if (!profile) return; setName(profile.display_name); setTimezone(profile.timezone); setVersion(profile.version); setError(''); setNotice(''); }
  async function save() {
    if (version === null || !name.trim() || !timezone.trim()) return;
    try { new Intl.DateTimeFormat('en', { timeZone: timezone }).format(); }
    catch { setError('Enter a valid IANA timezone.'); return; }
    setBusy(true); setError('');
    try { await saveSettings({ expected_version: version, display_name: name.trim(), timezone: timezone.trim() }); setVersion(null); setNotice('System settings saved. Stored timestamps are unchanged.'); }
    catch (err) { setError(adminError(err)); } finally { setBusy(false); }
  }
  return <FeaturePage title="System Settings" subtitle="Manage installation settings and time display.">
    <Card title="Installation settings" action={version === null && <Button icon={<Pencil size={14} />} size="sm" variant="outline" onClick={edit}>Edit settings</Button>}>
      {version === null ? <dl className="grid gap-3 sm:grid-cols-2">
        <div><dt className="text-xs text-fx-muted">Display name</dt><dd className="break-words font-medium">{profile.display_name}</dd></div>
        <div><dt className="text-xs text-fx-muted">Timezone</dt><dd>{profile.timezone}</dd></div>
      </dl> :
        <div className="space-y-3 text-[13px]"><label className="fx-field-label block">Display name<TextInput className="mt-1" value={name} onChange={e => setName(e.target.value)} /></label>
          <label className="fx-field-label block">Timezone (IANA)<TextInput className="mt-1" value={timezone} onChange={e => setTimezone(e.target.value)} /></label>
          <p className="text-xs text-fx-muted">The installation timezone is separate from your display timezone. Existing schedules keep their own zones.</p>
          <div className="flex gap-2"><Button icon={<Save size={14} aria-hidden="true" />} disabled={busy} onClick={() => void save()}>Save settings</Button><Button variant="outline" onClick={() => setVersion(null)}>Cancel</Button></div></div>}
      {error && <InlineNotice className="my-2">{error}</InlineNotice>}{notice && <InlineNotice tone="success" className="mt-2">{notice}</InlineNotice>}
    </Card>
    <Card title="Date & Time"><p className="text-[13px]">Installation timezone · {profile.timezone}</p>
      <p className="text-[13px]">Your display · {displayTimeZone()} · {displayLocale()} · {displayNumber(1234.56)} kW</p>
      <p className="text-xs text-fx-muted">Historian exports use UTC and a decimal point. Production shifts follow their configured timezone.</p>
      {reports?.capabilities.includes('reports.shifts') && <Link className="text-[13px] font-medium text-fx-primary underline hover:no-underline" to="/reports/schedules?tab=shifts">Manage production shifts</Link>}
    </Card>
    <Card title="System Information"><dl className="grid gap-2 text-[13px] sm:grid-cols-2">
      {([['Installation', profile.installation_id], ['Role', profile.role], ['Release', profile.release_version || 'Unknown'],
        ['Schema version', profile.schema_version], ['Settings revision', profile.version]] as const).map(([label, value]) =>
        <div key={label} className="break-all"><dt className="text-xs text-fx-muted">{label}</dt><dd className={label === 'Installation' ? 'font-mono text-xs' : undefined}>{value}</dd></div>)}</dl>
    </Card>
    <BrowserTracePanel />
    <Card title="System Health"><Link to="/administration/health" className="text-[13px] font-medium text-fx-primary underline hover:no-underline">Open health and capacity</Link></Card>
    <Card title="Software Updates"><Link to="/administration/software-updates" className="text-[13px] font-medium text-fx-primary underline hover:no-underline">View software update status</Link></Card>
  </FeaturePage>;
}
