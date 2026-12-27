import { clearFirstRunHandoff, firstRunHeader } from '../../features/installation/firstRun';
import React, { useEffect, useRef, useState } from 'react';
import { Navigate, useNavigate } from 'react-router-dom';
import {
  ArrowLeft,
  ArrowRight,
  Building2,
  Check,
  Clock3,
  Cpu,
  Globe,
  Loader2,
  Mail,
  RefreshCw,
  Server,
  UserRound,
} from 'lucide-react';
import { AuthShell } from '../../features/auth/components/AuthShell';
import { AuthAlert } from '../../features/auth/components/AuthAlert';
import { AuthField } from '../../features/auth/components/AuthField';
import { PasswordField } from '../../features/auth/components/PasswordField';
import { useAuth } from '../../features/auth/context/AuthProvider';
import type { AuthApiError } from '../../features/auth/services/authClient';
import {
  passwordChecks,
  validateConfirmPassword,
  validateEmail,
  validateFullName,
  validateNewPassword,
  validateUsername,
  type FieldErrors,
} from '../../features/auth/schemas/authSchemas';
import {
  getHealthReadyVerbose,
  setupInstallation,
  useInstallation,
  type InstallationRole,
} from '../../features/installation';

const ROLE_STORAGE_KEY = 'fx_setup_role';

const COMMON_TIMEZONES = [
  'UTC',
  'Asia/Singapore',
  'Asia/Tokyo',
  'Europe/London',
  'Europe/Berlin',
  'America/New_York',
  'America/Chicago',
  'America/Los_Angeles',
];

function detectTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

function timezoneSuggestions(): string[] {
  const detected = detectTimezone();
  return [detected, ...COMMON_TIMEZONES.filter((tz) => tz !== detected)].slice(0, 4);
}

function readStoredRole(): InstallationRole {
  try {
    const v = sessionStorage.getItem(ROLE_STORAGE_KEY);
    return v === 'CENTER' ? 'CENTER' : 'EDGE';
  } catch {
    return 'EDGE';
  }
}

function makeUuid(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = Math.floor(Math.random() * 16);
    return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16);
  });
}

export const SetupPage: React.FC = () => {
  const navigate = useNavigate();
  const { isAuthenticated, setupCodeRequired, refreshSession, signIn, state } = useAuth();
  const { loading: installLoading, setupRequired, refresh: refreshInstallation } = useInstallation();

  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [role, setRole] = useState<InstallationRole>(readStoredRole);
  const [displayName, setDisplayName] = useState('');
  const [timezone, setTimezone] = useState(detectTimezone);
  const [advertisedEndpoint, setAdvertisedEndpoint] = useState('');
  const [fullName, setFullName] = useState('');
  const [email, setEmail] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [generatedPassword, setGeneratedPassword] = useState(false);
  const [signInFailed, setSignInFailed] = useState(false);
  const [showHints, setShowHints] = useState(false);

  const [errors, setErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const [readyState, setReadyState] = useState<'starting' | 'ready' | 'error'>('starting');
  const [readyDetail, setReadyDetail] = useState('Starting services and verifying runtime readiness…');
  const idempotencyKeyRef = useRef<string>(makeUuid());

  const checks = passwordChecks(password, username);

  const canGeneratePassword = typeof globalThis.crypto?.getRandomValues === 'function';
  const generatePassword = () => {
    if (!canGeneratePassword) return;
    const bytes = globalThis.crypto.getRandomValues(new Uint8Array(24));
    const generated = Array.from(bytes, (value) => value.toString(16).padStart(2, '0')).join('') + 'aA7!';
    if (validateNewPassword(generated, username)) {
      setFormError('Choose a different username or enter a password manually.');
      return;
    }
    setFormError(null);
    setPassword(generated);
    setConfirmPassword(generated);
    setGeneratedPassword(true);
  };

  const selectRole = (next: InstallationRole) => {
    setRole(next);
    try {
      sessionStorage.setItem(ROLE_STORAGE_KEY, next);
    } catch {
      // Ignore storage errors
    }
  };

  const pollReadiness = async () => {
    setReadyState('starting');
    setReadyDetail('Starting services and verifying runtime readiness…');
    for (let attempt = 0; attempt < 15; attempt++) {
      try {
        const res = await getHealthReadyVerbose();
        if (res.status === 'ready') {
          setReadyState('ready');
          setReadyDetail(`${role === 'CENTER' ? 'Center' : 'Edge'} node services are ready.`);
          await refreshSession().catch(() => {});
          await refreshInstallation().catch(() => {});
          return;
        }
      } catch {
        // Worker may still be booting right after profile commit
      }
      await new Promise((r) => setTimeout(r, 1000));
    }
    setReadyState('error');
    setReadyDetail('Services are still initializing. Click Retry to check readiness again, or continue to sign in.');
  };

  useEffect(() => {
    if (step === 3 && !submitting) {
      void pollReadiness();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, submitting]);

  const validateStep2 = (): boolean => {
    const next: FieldErrors = {};
    const trimmedName = displayName.trim();
    if (!trimmedName || trimmedName.length > 100 || /[\x00-\x1f\x7f]/.test(trimmedName)) {
      next.displayName = 'Enter an installation name (1–100 printable characters).';
    }
    if (!timezone.trim()) {
      next.timezone = 'Enter a valid IANA timezone (e.g. Europe/Berlin, UTC).';
    }
    if (role === 'CENTER' && advertisedEndpoint.trim()) {
      try {
        const parsed = new URL(advertisedEndpoint.trim());
        if (parsed.protocol !== 'https:' || parsed.username || parsed.password || parsed.search || parsed.hash) {
          next.advertisedEndpoint = 'Use an https:// URL without credentials, query, or fragment.';
        }
      } catch {
        next.advertisedEndpoint = 'Enter a valid https:// URL.';
      }
    }

    const fullErr = validateFullName(fullName);
    if (fullErr) next.fullName = fullErr;
    const emailErr = validateEmail(email);
    if (emailErr) next.email = emailErr;
    const userErr = validateUsername(username);
    if (userErr) next.username = userErr;
    const passErr = validateNewPassword(password, username);
    if (passErr) next.password = passErr;
    const confErr = validateConfirmPassword(password, confirmPassword);
    if (confErr) next.confirmPassword = confErr;

    setErrors(next);
    const firstKey = Object.keys(next)[0];
    if (firstKey) {
      const idMap: Record<string, string> = {
        displayName: 'setup-display-name',
        timezone: 'setup-timezone',
        advertisedEndpoint: 'setup-endpoint',
        fullName: 'setup-full-name',
        email: 'setup-email',
        username: 'setup-username',
        password: 'setup-password',
        confirmPassword: 'setup-confirm-password',
      };
      const el = document.getElementById(idMap[firstKey] || '');
      if (el instanceof HTMLElement) el.focus();
      return false;
    }
    return true;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);
    if (!validateStep2()) return;

    if (state.status === 'checking' || (setupCodeRequired && !firstRunHeader())) {
      setFormError('Open FactoriX Manager, select this installation and choose Continue setup.');
      return;
    }
    setSubmitting(true);
    try {
      await setupInstallation({
        role,
        display_name: displayName.trim(),
        timezone: timezone.trim(),
        advertised_endpoint: role === 'CENTER' && advertisedEndpoint.trim() ? advertisedEndpoint.trim() : null,
        idempotency_key: idempotencyKeyRef.current,
        admin: {
          login: username.trim(),
          email: email.trim().toLowerCase(),
          password,
          full_name: fullName.trim(),
          locale: 'en',
        },
      });
      try {
        sessionStorage.removeItem(ROLE_STORAGE_KEY);
      } catch {
        // Ignore
      }
      clearFirstRunHandoff();
      setPassword('');
      setConfirmPassword('');
      setStep(3);
      try {
        await signIn(username.trim(), password);
        await refreshInstallation();
      } catch {
        setSignInFailed(true);
      }
    } catch (err) {
      const apiErr = err as AuthApiError;
      const mapped: FieldErrors = {};
      for (const f of apiErr.fieldErrors || []) {
        if (f.path === 'display_name') mapped.displayName = f.message || apiErr.message;
        else if (f.path === 'timezone') mapped.timezone = f.message || apiErr.message;
        else if (f.path === 'advertised_endpoint') mapped.advertisedEndpoint = f.message || apiErr.message;
        else if (f.path === 'login') mapped.username = f.message || apiErr.message;
        else if (f.path === 'email') mapped.email = f.message || apiErr.message;
        else if (f.path === 'password') mapped.password = f.message || apiErr.message;
        else if (f.path === 'full_name') mapped.fullName = f.message || apiErr.message;
      }
      if (Object.keys(mapped).length > 0) setErrors(mapped);
      setFormError(apiErr.message || 'Could not complete installation setup.');
    } finally {
      setSubmitting(false);
    }
  };

  if (!installLoading && !setupRequired && step !== 3) {
    return <Navigate to={isAuthenticated ? '/overview' : '/login'} replace />;
  }

  if (step === 3 && isAuthenticated && !installLoading && !setupRequired) {
    return <Navigate to="/overview" replace />;
  }
  if (step !== 3 && state.status !== 'checking' && setupCodeRequired && !firstRunHeader()) {
    return (
      <AuthShell variant="register">
        <h1 className="text-xl font-semibold text-[#111B37]">Continue from FactoriX Manager</h1>
        <p className="mt-2 text-[#657794]">Open FactoriX Manager, select this installation and choose Continue setup.</p>
      </AuthShell>
    );
  }

  return (
    <AuthShell variant="register">
      <div className="flex flex-col items-center text-center">
        <span className="inline-flex items-center gap-1.5 rounded-full border border-[#D4DFEC] bg-[#F8FAFC] px-3 py-1 text-[11px] font-bold uppercase tracking-wider text-[#334568]">
          FactoriX · Initial setup · {step < 3 ? `Step ${step} of 2` : 'Starting'}
        </span>
        <h1 className="mt-3 text-[26px] font-bold tracking-tight text-[#111B37]">
          {step === 1
            ? 'Choose deployment mode'
            : step === 2
              ? `Configure ${role === 'CENTER' ? 'Center' : 'Edge'} installation`
              : 'Preparing your node'}
        </h1>
        <p className="mt-2 max-w-[560px] text-[14px] text-[#657794]">
          {step === 1
            ? 'Select the permanent role for this FactoriX node. Edge operates autonomously at a site; Center aggregates multiple Edge installations.'
            : step === 2
              ? 'Name this installation and create the initial administrator account.'
              : readyDetail}
        </p>
      </div>

      {step === 1 && (
        <div className="mt-6 space-y-5">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4" role="radiogroup" aria-label="Deployment mode">
            <button
              type="button"
              role="radio"
              aria-checked={role === 'EDGE'}
              onClick={() => selectRole('EDGE')}
              className={`text-left rounded-2xl border-2 p-5 transition-all cursor-pointer ${
                role === 'EDGE'
                  ? 'border-[#0B2545] bg-[#F6F9FE] shadow-sm'
                  : 'border-[#E3EAF3] bg-white hover:border-[#CBD5E1]'
              }`}
            >
              <div className="flex items-center justify-between">
                <div className="w-10 h-10 rounded-xl bg-[#0B2545] text-white flex items-center justify-center">
                  <Cpu className="w-5 h-5" aria-hidden="true" />
                </div>
                <span className="text-[11px] font-bold px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">
                  Default
                </span>
              </div>
              <div className="mt-3 text-[16px] font-bold text-[#111B37]">Edge</div>
              <p className="mt-1 text-[13px] text-[#657794] leading-relaxed">
                Collect OT signals, store time-series history locally, run models, and view local dashboards.
              </p>
              <p className="mt-2 text-[12px] font-medium text-[#334568]">
                Works independently without Center.
              </p>
            </button>

            <button
              type="button"
              role="radio"
              aria-checked={role === 'CENTER'}
              onClick={() => selectRole('CENTER')}
              className={`text-left rounded-2xl border-2 p-5 transition-all cursor-pointer ${
                role === 'CENTER'
                  ? 'border-[#0B2545] bg-[#F6F9FE] shadow-sm'
                  : 'border-[#E3EAF3] bg-white hover:border-[#CBD5E1]'
              }`}
            >
              <div className="flex items-center justify-between">
                <div className="w-10 h-10 rounded-xl bg-[#334568] text-white flex items-center justify-center">
                  <Server className="w-5 h-5" aria-hidden="true" />
                </div>
                <span className="text-[11px] font-bold px-2 py-0.5 rounded-full bg-slate-100 text-[#475569]">
                  Multi-site
                </span>
              </div>
              <div className="mt-3 text-[16px] font-bold text-[#111B37]">Center</div>
              <p className="mt-1 text-[13px] text-[#657794] leading-relaxed">
                Pair trusted Edge nodes over LAN, replicate operational streams, and build cross-site models &amp; dashboards.
              </p>
              <p className="mt-2 text-[12px] font-medium text-[#334568]">
                Direct OT device collection is disabled on Center.
              </p>
            </button>
          </div>

          <div className="flex justify-end">
            <button
              type="button"
              onClick={() => setStep(2)}
              className="fx-auth-submit inline-flex items-center justify-center gap-2 !w-auto px-6"
            >
              Continue
              <ArrowRight className="w-4 h-4" aria-hidden="true" />
            </button>
          </div>
        </div>
      )}

      {step === 2 && (
        <form className="mt-6 space-y-4" onSubmit={handleSubmit} noValidate>
          {formError && <AuthAlert tone="error">{formError}</AuthAlert>}

          <div className="flex items-center justify-between rounded-xl border border-[#E3EAF3] bg-[#F9FAFD] px-3.5 py-2.5 text-[13px]">
            <span className="text-[#475569]">
              Selected role: <strong className="text-[#111B37]">{role}</strong>
            </span>
            <button
              type="button"
              onClick={() => setStep(1)}
              className="inline-flex items-center gap-1 font-semibold text-[#134074] hover:underline"
            >
              <ArrowLeft className="w-3.5 h-3.5" aria-hidden="true" />
              Change mode
            </button>
          </div>

          <div className="fx-auth-two-col">
            <AuthField
              id="setup-display-name"
              label="Installation name"
              value={displayName}
              onChange={setDisplayName}
              placeholder={role === 'CENTER' ? 'e.g. HQ Enterprise Center' : 'e.g. Production Edge'}
              error={errors.displayName}
              icon={Building2}
              autoFocus
            />
            <div>
              <AuthField
                id="setup-timezone"
                label="Timezone (IANA)"
                value={timezone}
                onChange={setTimezone}
                placeholder={detectTimezone()}
                error={errors.timezone}
                icon={Clock3}
              />
              <div className="mt-1 flex flex-wrap gap-1">
                {timezoneSuggestions().map((tz) => (
                  <button
                    key={tz}
                    type="button"
                    onClick={() => setTimezone(tz)}
                    className="rounded border border-[#E3EAF3] bg-white px-1.5 py-0.5 text-[11px] text-[#657794] hover:border-[#0B2545] hover:text-[#111B37]"
                  >
                    {tz}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {role === 'CENTER' && (
            <AuthField
              id="setup-endpoint"
              label="Reachable HTTPS endpoint (optional)"
              value={advertisedEndpoint}
              onChange={setAdvertisedEndpoint}
              placeholder="https://center-host.local:8443"
              error={errors.advertisedEndpoint}
              icon={Globe}
            />
          )}

          <div className="border-t border-[#E3EAF3] pt-3">
            <p className="mb-3 text-[12px] font-bold uppercase tracking-wider text-[#657794]">
              Initial Administrator Account
            </p>
            <div className="space-y-4">
              <div className="fx-auth-two-col">
                <AuthField
                  id="setup-full-name"
                  label="Full name"
                  value={fullName}
                  onChange={setFullName}
                  autoComplete="name"
                  placeholder="Enter your full name"
                  error={errors.fullName}
                  icon={UserRound}
                />
                <AuthField
                  id="setup-email"
                  label="Work email"
                  value={email}
                  onChange={setEmail}
                  type="email"
                  autoComplete="email"
                  placeholder="admin@company.com"
                  error={errors.email}
                  icon={Mail}
                />
              </div>

              <AuthField
                id="setup-username"
                label="Username"
                value={username}
                onChange={setUsername}
                autoComplete="username"
                placeholder="admin"
                error={errors.username}
                icon={UserRound}
              />

              <div className="fx-auth-two-col">
                <PasswordField
                  id="setup-password"
                  label="Password"
                  value={password}
                  onChange={setPassword}
                  onFocus={() => setShowHints(true)}
                  autoComplete="new-password"
                  placeholder="Enter password"
                  error={errors.password}
                />
                <PasswordField
                  id="setup-confirm-password"
                  label="Confirm password"
                  value={confirmPassword}
                  onChange={setConfirmPassword}
                  autoComplete="new-password"
                  placeholder="Confirm password"
                  error={errors.confirmPassword}
                />
              </div>

              {showHints && (
                <div className="rounded-xl border border-[#E3EAF3] bg-[#F9FAFD] p-3 space-y-1.5 text-[13px]">
                  {[
                    { ok: checks.length, label: 'At least 12 characters' },
                    { ok: checks.classes, label: 'At least 3 character groups' },
                    { ok: checks.noUsername, label: 'Does not contain your username' },
                  ].map((item) => (
                    <div key={item.label} className={`flex items-center gap-2 ${item.ok ? 'text-emerald-700 font-medium' : 'text-[#657794]'}`}>
                      <Check className={`w-4 h-4 ${item.ok ? 'text-emerald-600' : 'text-[#94A3B8]'}`} aria-hidden="true" />
                      {item.label}
                    </div>
                  ))}
                </div>
              )}

              {canGeneratePassword && (
                <button type="button" onClick={generatePassword} className="text-sm font-semibold text-[#334568]">
                  Generate strong password
                </button>
              )}
              {generatedPassword && (
                <p className="text-sm text-[#657794]">Save this password in your password manager before continuing.</p>
              )}
            </div>
          </div>

          <div className="flex items-center justify-between pt-2">
            <button
              type="button"
              onClick={() => setStep(1)}
              disabled={submitting}
              className="rounded-xl border border-[#D4DFEC] bg-white px-4 py-2.5 text-[14px] font-semibold text-[#334568] hover:bg-[#F8FAFC] disabled:opacity-50"
            >
              Back
            </button>
            <button
              type="submit"
              disabled={submitting}
              className="fx-auth-submit inline-flex items-center justify-center gap-2 !w-auto px-6"
            >
              {submitting ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                  Creating installation…
                </>
              ) : (
                'Create account and sign in'
              )}
            </button>
          </div>
        </form>
      )}

      {step === 3 && (
        <div className="mt-6 rounded-2xl border border-[#E3EAF3] bg-[#F9FAFD] p-6 text-center space-y-4">
          <div className="flex justify-center">
            {readyState === 'starting' ? (
              <Loader2 className="w-8 h-8 animate-spin text-[#0B2545]" aria-hidden="true" />
            ) : readyState === 'ready' ? (
              <div className="w-10 h-10 rounded-full bg-emerald-100 text-emerald-700 flex items-center justify-center">
                <Check className="w-5 h-5" aria-hidden="true" />
              </div>
            ) : (
              <RefreshCw className="w-8 h-8 text-amber-600" aria-hidden="true" />
            )}
          </div>
          <div className="text-[15px] font-semibold text-[#111B37]">
            {readyState === 'starting' ? 'Starting services…' : readyState === 'ready' ? 'Installation ready' : 'Waiting for services'}
          </div>
          <p className="text-[13px] text-[#657794]">{readyDetail}</p>
          {signInFailed && <p role="alert">Your account was created. Sign in with your saved password.</p>}
          <div className="flex items-center justify-center gap-3 pt-2">
            {readyState === 'error' && (
              <button
                type="button"
                onClick={() => void pollReadiness()}
                className="rounded-xl border border-[#D4DFEC] bg-white px-4 py-2 text-[13px] font-semibold text-[#334568] hover:bg-[#F8FAFC]"
              >
                Retry readiness check
              </button>
            )}
            <button
              type="button"
              onClick={() => navigate('/login', { replace: true })}
              disabled={submitting}
              className="fx-auth-submit inline-flex items-center justify-center gap-2 !w-auto px-6"
            >
              Continue to sign in
              <ArrowRight className="w-4 h-4" aria-hidden="true" />
            </button>
          </div>
        </div>
      )}
    </AuthShell>
  );
};
