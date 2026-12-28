import React, { useState } from 'react'
import { ArrowRight, ChevronRight, UserRound } from 'lucide-react'
import { Link, useLocation, useSearchParams } from 'react-router-dom'
import { AuthAlert } from '../components/AuthAlert'
import { AuthField } from '../components/AuthField'
import { AuthShell } from '../components/AuthShell'
import { AuthStatusFooter } from '../components/AuthStatusFooter'
import { PasswordField } from '../components/PasswordField'
import { useAuth } from '../context/AuthProvider'
import { mapAuthError } from '../services/authClient'
import { validateLoginIdentity, validatePasswordRequired } from '../schemas/authSchemas'

export const LoginPage: React.FC = () => {
  const { isFirstRun, signIn } = useAuth()
  const location = useLocation()
  const [params] = useSearchParams()
  const [login, setLogin] = useState('')
  const [password, setPassword] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [serverError, setServerError] = useState('')
  const [pending, setPending] = useState(false)

  const onSubmit = async (event: React.FormEvent) => {
    event.preventDefault()
    const next = {
      login: validateLoginIdentity(login) || '',
      password: validatePasswordRequired(password) || '',
    }
    setErrors(Object.fromEntries(Object.entries(next).filter(([, value]) => value)))
    if (next.login || next.password) return
    setPending(true)
    setServerError('')
    try {
      await signIn(login.trim(), password)
    } catch (error) {
      setServerError(mapAuthError(error, 'Sign in failed.'))
    } finally {
      setPending(false)
    }
  }

  return (
    <AuthShell variant="login">
      <div className="text-center">
        <h1 className="text-[32px] sm:text-[36px] font-extrabold text-[#111B37] tracking-tight">
          Sign in to FactoriX
        </h1>
        <p className="mt-2 text-[15px] sm:text-[16px] text-[#657794] max-w-[480px] mx-auto leading-normal">
          Access the IIoT platform to manage Data Collection, Signals, and real-time operations.
        </p>
      </div>

      {(location.state as { expired?: boolean } | null)?.expired && (
        <div className="mt-6">
          <AuthAlert tone="info">Your session ended. Sign in again to return to the previous page.</AuthAlert>
        </div>
      )}
      {params.get('created') === '1' && (
        <div className="mt-6">
          <AuthAlert tone="success">Administrator created. Sign in with your username and password.</AuthAlert>
        </div>
      )}
      {params.get('setup') === 'done' && (
        <div className="mt-6">
          <AuthAlert tone="info">This installation is ready. Sign in with your existing account.</AuthAlert>
        </div>
      )}
      {params.get('reset') === 'success' && (
        <div className="mt-6">
          <AuthAlert tone="success">Password updated. Sign in with your new password.</AuthAlert>
        </div>
      )}

      <form className="mt-7 space-y-5" onSubmit={onSubmit} noValidate>
        <AuthField
          id="login-identity"
          label="Email or username"
          value={login}
          onChange={setLogin}
          autoComplete="username"
          placeholder="Enter your email or username"
          error={errors.login}
          icon={UserRound}
          autoFocus
        />
        <PasswordField
          id="login-password"
          label="Password"
          value={password}
          onChange={setPassword}
          autoComplete="current-password"
          placeholder="Enter your password"
          error={errors.password}
        />
        <div className="flex justify-end text-[14px] pt-0.5">
          <Link to="/forgot-password" className="font-semibold text-[#EF1B24] no-underline hover:underline">
            Forgot password?
          </Link>
        </div>
        {serverError ? <AuthAlert>{serverError}</AuthAlert> : null}
        <button type="submit" className="fx-auth-button-primary mt-2" disabled={pending} aria-busy={pending}>
          {pending ? 'Signing in…' : 'Sign in'}
          {!pending && <ArrowRight className="w-5 h-5 ml-1" aria-hidden="true" />}
        </button>
      </form>

      {isFirstRun && (
        <Link
          to="/register"
          className="mt-6 flex min-h-[44px] items-center justify-center gap-1.5 rounded-[10px] border border-[#E3EAF3] bg-white text-[15px] font-semibold text-[#334568] hover:bg-[#F9FAFC]"
        >
          Create the first administrator
          <ChevronRight className="w-4 h-4" aria-hidden="true" />
        </Link>
      )}

      <AuthStatusFooter variant="login" />
    </AuthShell>
  )
}
