import type { ReactNode } from 'react'
import { Navigate, Outlet, useLocation } from 'react-router'
import { Loader2 } from 'lucide-react'

import { useAuth } from '@/auth/AuthProvider'
import { needsProfile, patientProfilePath, roleHome, type Role } from '@/auth/roles'

function FullPageMessage({ children }: { children: ReactNode }) {
  return <div className="flex min-h-svh items-center justify-center p-4 text-sm text-muted-foreground">{children}</div>
}

function Loading() {
  return (
    <FullPageMessage>
      <Loader2 className="mr-2 size-4 animate-spin" /> Loading your account…
    </FullPageMessage>
  )
}

/**
 * Renders its routes only for the given Role. Signed-out visitors go to sign-in;
 * other Roles are sent to their own home, so they never see this Role's screens.
 * (The backend enforces the same rule with require_role; this only hides screens.)
 */
export function RequireRole({ role }: { role: Role }) {
  const { state } = useAuth()
  const location = useLocation()

  if (state.status === 'loading') return <Loading />
  if (state.status === 'error') return <FullPageMessage>{state.message}</FullPageMessage>
  if (state.status === 'signedOut') return <Navigate to="/sign-in" replace state={{ from: location.pathname }} />
  if (state.me.role !== role) return <Navigate to={roleHome[state.me.role]} replace />
  // Story 5: a Patient completes their profile before anything else.
  if (needsProfile(state.me) && location.pathname !== patientProfilePath) {
    return <Navigate to={patientProfilePath} replace />
  }
  return <Outlet />
}

/** Sign-in, sign-up and forgot-password: a signed-in user is sent to their home. */
export function PublicOnly() {
  const { state } = useAuth()
  const location = useLocation()

  if (state.status === 'loading') return <Loading />
  if (state.status === 'signedIn') {
    const from = (location.state as { from?: string } | null)?.from
    const home = roleHome[state.me.role]
    // Return to the page that sent them to sign-in, but only if it belongs to their Role.
    return <Navigate to={from && from.startsWith(home) ? from : home} replace />
  }
  return <Outlet />
}

/** "/" goes to the signed-in user's home, otherwise to sign-in. */
export function RootRedirect() {
  const { state } = useAuth()

  if (state.status === 'loading') return <Loading />
  if (state.status === 'error') return <FullPageMessage>{state.message}</FullPageMessage>
  return <Navigate to={state.status === 'signedIn' ? roleHome[state.me.role] : '/sign-in'} replace />
}
