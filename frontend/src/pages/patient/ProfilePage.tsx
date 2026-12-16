import { useEffect, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router'
import { CheckCircle2, Loader2 } from 'lucide-react'

import { useAuth } from '@/auth/AuthProvider'
import { roleHome } from '@/auth/roles'
import { FormError } from '@/components/AuthLayout'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select } from '@/components/ui/select'
import { api, fieldErrors } from '@/lib/api'

type Gender = 'Male' | 'Female' | 'Other'

/** GET/PUT /profile. */
type Profile = {
  name: string
  phone: string | null
  age: number | null
  gender: Gender | null
  email: string | null
  profile_complete: boolean
}

type Form = { name: string; phone: string; age: string; gender: Gender | '' }

const toForm = (p: Profile): Form => ({
  name: p.name,
  phone: p.phone ?? '',
  age: p.age === null ? '' : String(p.age),
  gender: p.gender ?? '',
})

/**
 * Stories 5 and 6. A Patient whose profile is incomplete is sent here before
 * anything else ("Complete your profile"); later it is the page to edit it.
 */
export function ProfilePage() {
  const { state, refreshMe } = useAuth()
  const navigate = useNavigate()
  const completing = state.status === 'signedIn' && state.me.profile_complete === false

  const [profile, setProfile] = useState<Profile | null>(null)
  const [form, setForm] = useState<Form>({ name: '', phone: '', age: '', gender: '' })
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    api.get<Profile>('/profile').then(
      (p) => {
        setProfile(p)
        setForm(toForm(p))
      },
      () => setError('Could not load your profile. Refresh the page to try again.'),
    )
  }, [])

  const set = (key: keyof Form) => (event: { target: { value: string } }) => {
    setForm((f) => ({ ...f, [key]: event.target.value }))
    setSaved(false)
  }

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    setErrors({})
    try {
      const updated = await api.put<Profile>('/profile', {
        name: form.name,
        phone: form.phone,
        age: form.age === '' ? null : Number(form.age),
        gender: form.gender || null,
      })
      setProfile(updated)
      setForm(toForm(updated))
      setSaved(true)
      if (completing) {
        await refreshMe()
        navigate(roleHome.Patient, { replace: true })
      }
    } catch (err) {
      const byField = fieldErrors(err)
      if (Object.keys(byField).length) setErrors(byField)
      else setError('Could not save your profile. Try again.')
    } finally {
      setBusy(false)
    }
  }

  const field = (key: keyof Form) => ({ 'aria-invalid': Boolean(errors[key]) || undefined })
  const message = (key: keyof Form) =>
    errors[key] && <p className="text-sm text-destructive">{key === 'gender' || key === 'age' ? fixMessage(key, errors[key]) : errors[key]}</p>

  return (
    <section className="mx-auto max-w-md space-y-6">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">{completing ? 'Complete your profile' : 'Your profile'}</h1>
        <p className="text-muted-foreground">
          {completing
            ? 'Before you book, tell us how the Clinic can reach you.'
            : 'Keep your contact details up to date.'}
        </p>
      </div>

      {!profile && !error && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}

      <FormError message={error} />

      {profile && (
        <form className="space-y-4 rounded-lg border bg-card p-4 sm:p-6" onSubmit={onSubmit} noValidate>
          <div className="space-y-2">
            <Label htmlFor="name">Full name</Label>
            <Input id="name" autoComplete="name" required value={form.name} onChange={set('name')} {...field('name')} />
            {message('name')}
          </div>
          <div className="space-y-2">
            <Label htmlFor="phone">Mobile number</Label>
            <Input
              id="phone"
              type="tel"
              inputMode="tel"
              autoComplete="tel"
              placeholder="0300 1234567"
              required
              value={form.phone}
              onChange={set('phone')}
              {...field('phone')}
            />
            {message('phone')}
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-2">
              <Label htmlFor="age">Age</Label>
              <Input
                id="age"
                type="number"
                inputMode="numeric"
                min={0}
                max={120}
                required
                value={form.age}
                onChange={set('age')}
                {...field('age')}
              />
              {message('age')}
            </div>
            <div className="space-y-2">
              <Label htmlFor="gender">Gender</Label>
              <Select id="gender" required value={form.gender} onChange={set('gender')} {...field('gender')}>
                <option value="" disabled>
                  Choose…
                </option>
                <option>Female</option>
                <option>Male</option>
                <option>Other</option>
              </Select>
              {message('gender')}
            </div>
          </div>
          {profile.email && (
            <div className="space-y-2">
              <Label htmlFor="email">Email</Label>
              <Input id="email" value={profile.email} disabled readOnly />
              <p className="text-xs text-muted-foreground">Appointment emails go here. It comes from your sign-in.</p>
            </div>
          )}
          <div className="flex items-center gap-3">
            <Button type="submit" disabled={busy}>
              {busy && <Loader2 className="animate-spin" />}
              {completing ? 'Save and continue' : 'Save changes'}
            </Button>
            {saved && !completing && (
              <span className="flex items-center gap-1 text-sm text-primary">
                <CheckCircle2 className="size-4" /> Saved
              </span>
            )}
          </div>
        </form>
      )}
    </section>
  )
}

/** Pydantic's own messages for a missing or non-numeric field are technical; say it plainly. */
function fixMessage(key: 'age' | 'gender', raw: string): string {
  if (key === 'gender') return 'Choose a gender.'
  return raw.startsWith('Enter') ? raw : 'Enter your age in years.'
}
