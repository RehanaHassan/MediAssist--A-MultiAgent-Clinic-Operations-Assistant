import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { onAuthStateChanged, signOut as firebaseSignOut } from 'firebase/auth'

import { ApiError, api, setSessionExpiredHandler, setTokenProvider } from '@/lib/api'
import { auth } from '@/lib/firebase'
import type { Me } from '@/auth/roles'

export type AuthState =
  | { status: 'loading' }
  | { status: 'signedOut'; notice?: string }
  | { status: 'signedIn'; me: Me }
  | { status: 'error'; message: string }

type AuthContextValue = {
  state: AuthState
  signOut: () => Promise<void>
  /** Re-reads GET /me, e.g. after the Patient completes their profile. */
  refreshMe: () => Promise<void>
}

const AuthContext = createContext<AuthContextValue | null>(null)

const detailOf = (error: unknown) =>
  error instanceof ApiError && typeof error.body === 'object' && error.body !== null
    ? (error.body as { detail?: unknown }).detail
    : undefined

/** GET /me; a first-time Firebase user (new sign-up or first Google sign-in) is registered as a Patient. */
async function loadMe(): Promise<Me> {
  try {
    return await api.get<Me>('/me')
  } catch (error) {
    if (error instanceof ApiError && error.status === 403 && detailOf(error) === 'not_registered') {
      return api.post<Me>('/auth/register')
    }
    throw error
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>(
    auth ? { status: 'loading' } : { status: 'error', message: 'Sign-in is not configured: set the VITE_FIREBASE_* variables in .env.' },
  )
  // Ignores a slow /me answer for a user who has already signed out or been replaced.
  const generation = useRef(0)

  const resolve = useCallback(async (run: number) => {
    try {
      const me = await loadMe()
      if (run === generation.current) setState({ status: 'signedIn', me })
    } catch (error) {
      if (run !== generation.current) return
      if (error instanceof ApiError && error.status === 403 && detailOf(error) === 'inactive') {
        generation.current += 1
        setTokenProvider(async () => null)
        if (auth) await firebaseSignOut(auth)
        setState({ status: 'signedOut', notice: 'This account has been deactivated. Contact the clinic.' })
        return
      }
      const message = error instanceof Error ? error.message : String(error)
      setState({ status: 'error', message: `Could not load your account: ${message}` })
    }
  }, [])

  useEffect(() => {
    if (!auth) return
    return onAuthStateChanged(auth, (user) => {
      const run = ++generation.current
      if (!user) {
        setTokenProvider(async () => null)
        setState((previous) => (previous.status === 'signedOut' ? previous : { status: 'signedOut' }))
        return
      }
      setTokenProvider((forceRefresh) => user.getIdToken(forceRefresh))
      setState({ status: 'loading' })
      void resolve(run)
    })
  }, [resolve])

  const signOut = useCallback(async () => {
    generation.current += 1
    // Stop attaching the token at once, then let Firebase drop its persisted session,
    // so the next person on a shared computer starts signed out.
    setTokenProvider(async () => null)
    setState({ status: 'signedOut' })
    if (auth) await firebaseSignOut(auth)
  }, [])

  // MA-25: a refreshed token still refused (revoked, or the account was deleted): sign out
  // and say why, instead of leaving every screen failing.
  useEffect(() => {
    setSessionExpiredHandler(() => {
      generation.current += 1
      setTokenProvider(async () => null)
      setState({ status: 'signedOut', notice: 'Your session has expired. Please sign in again.' })
      if (auth) void firebaseSignOut(auth)
    })
    return () => setSessionExpiredHandler(() => undefined)
  }, [])

  const refreshMe = useCallback(async () => {
    if (!auth?.currentUser) return
    await resolve(generation.current)
  }, [resolve])

  const value = useMemo(() => ({ state, signOut, refreshMe }), [state, signOut, refreshMe])
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

// eslint-disable-next-line react/only-export-components
export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth must be used inside <AuthProvider>')
  return context
}
