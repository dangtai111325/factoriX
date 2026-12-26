import { sessionDestination } from '../loginDestination'
import React from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '../context/AuthProvider'
import { useInstallation } from '../../installation'

export const RequireAuth: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { state, isFirstRun } = useAuth()
  const { loading: installLoading, setupRequired } = useInstallation()
  const location = useLocation()

  if (state.status === 'checking' || installLoading) {
    return (
      <div className="min-h-screen bg-[#F6F8FC] flex items-center justify-center text-[#657794]">
        Opening FactoriX…
      </div>
    )
  }

  if (state.status !== 'authenticated') {
    const target = setupRequired ? '/setup' : isFirstRun ? '/register' : '/login'
    return <Navigate to={target} replace state={{ expired: state.expired, from: `${location.pathname}${location.search}${location.hash}` }} />
  }

  return <>{children}</>
}

export const GuestOnly: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { state } = useAuth()
  const { loading: installLoading, setupRequired } = useInstallation()
  const location = useLocation()
  if (state.status === 'checking' || installLoading) {
    return (
      <div className="min-h-screen bg-[#F6F8FC] flex items-center justify-center text-[#657794]">
        Opening FactoriX…
      </div>
    )
  }
  if (state.status === 'authenticated') {
    const target = sessionDestination(state.user.permissions, location.pathname === '/login' ? location.state?.from : undefined)
    return <Navigate to={target} replace />
  }
  if (setupRequired && !location.pathname.startsWith('/setup')) {
    return <Navigate to="/setup" replace />
  }
  return <>{children}</>
}
