import { InlineNotice } from '../../components/common/InlineNotice';
import { DataTable } from '../../components/common/DataTable';
import { FeaturePage } from '../../components/common/FeaturePage';
import { Check, Eye, KeyRound, Pencil, UserPlus } from 'lucide-react';
import { TextInput, Select, Checkbox } from '../../components/common/FormControls';
import { RemoteLoadingState } from '../../components/common/RemoteResourceState';
import React, { useEffect, useState } from 'react';
import { Badge } from '../../components/common/Badge';
import { Button } from '../../components/common/Button';
import { Card } from '../../components/common/Card';
import { SearchField } from '../../components/common/SearchPicker';
import { useAuth } from '../auth';
import { adminError, adminGet, adminWrite, hasPermission, type AdminUser, type Role } from './adminApi';

function UsersEditor({ user, roles, onDone, onCancel }: { user?: AdminUser; roles: Role[]; onDone: () => void; onCancel: () => void }) {
  const [login, setLogin] = useState(user?.login || '');
  const [email, setEmail] = useState(user?.email || '');
  const [name, setName] = useState(user?.full_name || '');
  const [role, setRole] = useState(user?.role || 'VIEWER');
  const [disabled, setDisabled] = useState(user?.disabled || false);
  const [password, setPassword] = useState('');
  const [locale, setLocale] = useState('en');
  const [timezone, setTimezone] = useState('UTC');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [review, setReview] = useState(false);
  async function save() {
    setBusy(true); setError('');
    try {
      if (user) await adminWrite('/admin/users/' + encodeURIComponent(user.id), { full_name: name, role, disabled }, 'PATCH');
      else await adminWrite('/admin/users', { login, email, full_name: name, role, password, locale, timezone });
      setPassword(''); onDone();
    } catch (err) { setError(adminError(err)); } finally { setBusy(false); }
  }
  return <Card title={user ? 'Edit user' : 'Create user'}><div className="space-y-3 text-[13px]">
    <div className="grid gap-3 sm:grid-cols-2">
      <label className="fx-field-label">Login<TextInput className="mt-1" value={login} disabled={!!user} autoComplete="off" onChange={e => setLogin(e.target.value)} /></label>
      <label className="fx-field-label">Email<TextInput type="email" className="mt-1" value={email} disabled={!!user} onChange={e => setEmail(e.target.value)} /></label>
      <label className="fx-field-label">Full name<TextInput className="mt-1" maxLength={120} value={name} onChange={e => setName(e.target.value)} /></label>
      <label className="fx-field-label">Role<Select className="mt-1" value={role} onChange={e => setRole(e.target.value)}>
        {roles.map(r => <option key={r.role} value={r.role}>{r.label}</option>)}</Select></label>
      {!user && <><label className="fx-field-label">Initial password<TextInput type="password" autoComplete="new-password" className="mt-1" value={password} onChange={e => setPassword(e.target.value)} /></label>
        <label className="fx-field-label">Locale<Select className="mt-1" value={locale} onChange={e => setLocale(e.target.value)}><option value="en">English</option><option value="vi">Tiếng Việt</option></Select></label>
        <label className="fx-field-label">Timezone<TextInput className="mt-1" value={timezone} onChange={e => setTimezone(e.target.value)} /></label></>}
    </div>
    {user && <label className="text-xs"><Checkbox checked={disabled} onChange={e => setDisabled(e.target.checked)} /> Account locked</label>}
    <details className="rounded border border-fx-border p-2"><summary className="cursor-pointer font-semibold">Role permissions</summary>
      <p className="break-words text-xs text-fx-muted">{roles.find(r => r.role === role)?.permissions.join(' · ') || 'No permissions available'}</p></details>
    {error && <InlineNotice className="my-2">{error}</InlineNotice>}
    {review ? <div className="rounded border border-fx-border p-3"><p>Confirm {user ? 'changes to' : 'creation of'} {login} with role {role}{disabled ? ' and locked access' : ''}.</p>
      <p className="text-xs text-fx-muted">Role and lock changes revoke existing sessions. The last active Administrator is protected.</p>
      <div className="mt-2 flex gap-2"><Button icon={<Check size={14} aria-hidden="true" />} disabled={busy} onClick={() => void save()}>Confirm</Button><Button variant="outline" onClick={() => setReview(false)}>Back</Button></div></div> :
      <div className="flex gap-2"><Button icon={<Eye size={14} aria-hidden="true" />} disabled={!login.trim() || !email.trim() || (!user && !password)} onClick={() => setReview(true)}>Review</Button>
        <Button variant="outline" onClick={onCancel}>Cancel</Button></div>}
  </div></Card>;
}
function PasswordReset({ user, onDone, onCancel }: { user: AdminUser; onDone: () => void; onCancel: () => void }) {
  const [password, setPassword] = useState('');
  const [repeat, setRepeat] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [review, setReview] = useState(false);
  async function save() {
    if (!password || password !== repeat) { setError('Passwords must match.'); return; }
    setBusy(true); setError('');
    try { await adminWrite('/admin/users/' + encodeURIComponent(user.id) + '/password', { new_password: password }); setPassword(''); setRepeat(''); onDone(); }
    catch (err) { setError(adminError(err)); } finally { setBusy(false); }
  }
  return <Card title={'Reset password · ' + user.login}><div className="space-y-2 text-[13px]">
    <label className="fx-field-label block">New password<TextInput type="password" autoComplete="new-password" className="mt-1" value={password} onChange={e => setPassword(e.target.value)} /></label>
    <label className="fx-field-label block">Confirm password<TextInput type="password" autoComplete="new-password" className="mt-1" value={repeat} onChange={e => setRepeat(e.target.value)} /></label>
    {error && <InlineNotice className="my-2">{error}</InlineNotice>}
    {review && <p>Confirm reset. All sessions for this account will be revoked.</p>}
    <div className="flex gap-2"><Button disabled={busy || !password || password !== repeat} onClick={() => review ? void save() : setReview(true)}>{review ? 'Confirm reset' : 'Review reset'}</Button>
      <Button variant="outline" onClick={onCancel}>Cancel</Button></div>
  </div></Card>;
}
export function UsersPage() {
  const { state } = useAuth();
  const allowed = state.status === 'authenticated' && hasPermission(state.user, 'admin.users');
  const [data, setData] = useState<{ items: AdminUser[]; roles: Role[] } | null>(null);
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [query, setQuery] = useState('');
  const [editing, setEditing] = useState<AdminUser | 'new' | null>(null);
  const [reset, setReset] = useState<AdminUser | null>(null);
  useEffect(() => {
    if (!allowed) return;
    const controller = new AbortController(); setError('');
    adminGet<{ items: AdminUser[] }>('/admin/users', controller.signal).then(async users => {
      const roles = await adminGet<{ items: Role[] }>('/admin/roles', controller.signal);
      if (!controller.signal.aborted) setData({ items: users.items, roles: roles.items });
    }).catch(err => { if (!controller.signal.aborted) setError(adminError(err)); });
    return () => controller.abort();
  }, [allowed, refresh]);
  if (!allowed) return <FeaturePage title="Users & Roles"><Card><InlineNotice className="my-2">User management permission is required.</InlineNotice></Card></FeaturePage>;
  const users = data?.items.filter(user => [user.login, user.full_name, user.email].some(value => value.toLowerCase().includes(query.toLowerCase()))) || [];
  const done = () => { setEditing(null); setReset(null); setRefresh(n => n + 1); };
  if (editing && data) return <FeaturePage title="Users & Roles"><UsersEditor user={editing === 'new' ? undefined : editing} roles={data.roles} onDone={done} onCancel={() => setEditing(null)} /></FeaturePage>;
  if (reset) return <FeaturePage title="Users & Roles"><PasswordReset user={reset} onDone={done} onCancel={() => setReset(null)} /></FeaturePage>;
  return <FeaturePage title="Users & Roles" subtitle="Manage accounts and inspect fixed role permissions."
    action={<Button icon={<UserPlus size={14} aria-hidden="true" />} size="sm" disabled={!data} onClick={() => setEditing('new')}>Create user</Button>}>
    <Card>    <div className="space-y-3 text-[13px]">
      <SearchField label="Search users" placeholder="Login, name or email" value={query} onChange={setQuery} />
      {error && <InlineNotice className="my-2">{error}</InlineNotice>}{!data && !error && <RemoteLoadingState subject="users" className="!py-5" />}
      {data && (users.length ? <DataTable label="User accounts" rows={users} rowKey={u => u.id} minWidth={520} columns={[
        { key: 'user', label: 'User', render: u => <div className="max-w-xs break-all"><strong>{u.full_name || u.login}</strong><p className="text-xs text-fx-muted">{u.login} · {u.email}</p></div> },
        { key: 'role', label: 'Role', render: u => data.roles.find(r => r.role === u.role)?.label || u.role },
        { key: 'status', label: 'Status', render: u => <Badge variant={u.disabled ? 'warning' : 'good'}>{u.disabled ? 'Locked' : 'Active'}</Badge> },
        { key: 'actions', label: 'Actions', render: u => <div className="flex flex-wrap gap-1">
          <Button size="sm" variant="outline" icon={<Pencil size={14} />} onClick={() => setEditing(u)}>Edit</Button>
          <Button size="sm" variant="outline" icon={<KeyRound size={14} />} onClick={() => setReset(u)}>Reset password</Button>
        </div> },
      ]} /> : <p className="py-5 text-center text-fx-muted">No users match this search.</p>)}
      {data && <details className="rounded border border-fx-border p-3"><summary className="cursor-pointer font-semibold">Role permission matrix</summary>
        {data.roles.map(r => <div key={r.role} className="border-b border-fx-border py-2"><strong>{r.label}</strong><p className="text-xs text-fx-muted">{r.permissions.join(' · ') || 'No permissions'}</p></div>)}</details>}
    </div>
  </Card></FeaturePage>;
}
