import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { GoogleAuthProvider, signInWithEmailAndPassword, signInWithPopup } from 'firebase/auth'

import { useAuth } from '@/auth/AuthProvider'
import { AuthLayout, FormError, GoogleIcon } from '@/components/AuthLayout'
import { BackendStatus } from '@/components/BackendStatus'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { auth, authErrorMessage } from '@/lib/firebase'

export function SignInPage() {
  const { state } = useAuth()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const notice = state.status === 'signedOut' ? state.notice : state.status === 'error' ? state.message : undefined

  // On success the AuthProvider loads /me and PublicOnly routes to the Role's home.
  const run = async (signIn: () => Promise<unknown>) => {
    if (!auth) return
    setError(null)
    setBusy(true)
    try {
      await signIn()
    } catch (err) {
      setError(authErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    void run(() => signInWithEmailAndPassword(auth!, email.trim(), password))
  }

  return (
    <AuthLayout title="Sign in" subtitle="Patients, Doctors, Receptionists and Admins all sign in here.">
      <FormError message={error ?? notice} />
      <form className="space-y-4" onSubmit={onSubmit}>
        <div className="space-y-2">
          <Label htmlFor="email">Email</Label>
          <Input id="email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </div>
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <Label htmlFor="password">Password</Label>
            <Link to="/forgot-password" state={{ email }} className="text-sm text-primary underline-offset-4 hover:underline">
              Forgot password?
            </Link>
          </div>
          <Input
            id="password"
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </div>
        <Button type="submit" className="w-full" disabled={busy}>
          Sign in
        </Button>
      </form>

      <div className="flex items-center gap-3 text-xs text-muted-foreground">
        <span className="h-px flex-1 bg-border" /> or <span className="h-px flex-1 bg-border" />
      </div>
      <Button
        variant="outline"
        className="w-full"
        disabled={busy}
        onClick={() => void run(() => signInWithPopup(auth!, new GoogleAuthProvider()))}
      >
        <GoogleIcon /> Sign in with Google
      </Button>

      <p className="text-center text-sm text-muted-foreground">
        New patient?{' '}
        <Link to="/sign-up" className="text-primary underline-offset-4 hover:underline">
          Create an account
        </Link>
      </p>
      <BackendStatus />
    </AuthLayout>
  )
}
