import { useState, type FormEvent } from 'react'
import { Link, useLocation } from 'react-router'
import { sendPasswordResetEmail } from 'firebase/auth'

import { AuthLayout, FormError } from '@/components/AuthLayout'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { auth, authErrorMessage } from '@/lib/firebase'

/** Firebase's password-reset email. Staff use it to replace the password an Admin gave them. */
export function ForgotPasswordPage() {
  const location = useLocation()
  const [email, setEmail] = useState((location.state as { email?: string } | null)?.email ?? '')
  const [error, setError] = useState<string | null>(null)
  const [sent, setSent] = useState(false)
  const [busy, setBusy] = useState(false)

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault()
    if (!auth) return
    setError(null)
    setBusy(true)
    try {
      await sendPasswordResetEmail(auth, email.trim())
      setSent(true)
    } catch (err) {
      setError(authErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthLayout title="Reset your password" subtitle="We'll email you a link to choose a new password.">
      {sent ? (
        <p role="status" className="rounded-md border bg-muted px-3 py-2 text-sm">
          If an account exists for <strong>{email.trim()}</strong>, a reset link is on its way. Check your inbox and
          spam folder.
        </p>
      ) : (
        <>
          <FormError message={error} />
          <form className="space-y-4" onSubmit={(e) => void onSubmit(e)}>
            <div className="space-y-2">
              <Label htmlFor="email">Email</Label>
              <Input id="email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
            </div>
            <Button type="submit" className="w-full" disabled={busy}>
              Send reset link
            </Button>
          </form>
        </>
      )}
      <p className="text-center text-sm">
        <Link to="/sign-in" className="text-primary underline-offset-4 hover:underline">
          Back to sign in
        </Link>
      </p>
    </AuthLayout>
  )
}
