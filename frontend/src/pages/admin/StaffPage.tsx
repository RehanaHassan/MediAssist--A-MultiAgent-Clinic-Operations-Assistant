import { useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { Loader2, UserPlus } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { DeactivateDialog } from '@/components/DeactivateDialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Select } from '@/components/ui/select'
import { api, errorMessage, fieldErrors } from '@/lib/api'
import { doctorSchedulePath, type StaffMember } from '@/lib/staff'
import { cn } from '@/lib/utils'

/** Story 58: Staff accounts. The Admin creates Receptionists and Doctors with an
 * initial password, and deactivates them. */
export function StaffPage() {
  const [staff, setStaff] = useState<StaffMember[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [version, setVersion] = useState(0)
  const [adding, setAdding] = useState(false)
  const [target, setTarget] = useState<StaffMember | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    api.get<StaffMember[]>('/staff').then(
      (list) => current && setStaff(list),
      () => current && setError('Could not load the Staff list. Refresh the page to try again.'),
    )
    return () => {
      current = false
    }
  }, [version])

  return (
    <section className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-2xl font-semibold tracking-tight">Staff</h1>
          <p className="text-muted-foreground">Who can sign in to MediAssist for the Clinic.</p>
        </div>
        {!adding && (
          <Button onClick={() => (setAdding(true), setNotice(null))}>
            <UserPlus /> Add Staff member
          </Button>
        )}
      </div>

      {notice && (
        <p role="status" className="rounded-md border border-primary/30 bg-primary/10 px-3 py-2 text-sm text-primary">
          {notice}
        </p>
      )}
      <FormError message={error} />

      {adding && (
        <NewStaffForm
          onCancel={() => setAdding(false)}
          onCreated={(member) => {
            setAdding(false)
            setNotice(
              `${member.name} can now sign in as ${member.email} with the password you set. They can change it with "Forgot password?" on the sign-in page.`,
            )
            setVersion((v) => v + 1)
          }}
        />
      )}

      {!staff && !error && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}
      {staff && (
        <ul className="divide-y rounded-lg border bg-card">
          {staff.map((member) => (
            <li key={member.id} className={cn('flex flex-col gap-2 p-4 sm:flex-row sm:items-center', !member.active && 'opacity-60')}>
              <div className="min-w-0 flex-1">
                <p className="font-medium">
                  {member.name || member.email}
                  {!member.active && (
                    <span className="ml-2 rounded-full bg-muted px-2 py-0.5 text-xs font-normal text-muted-foreground">Deactivated</span>
                  )}
                </p>
                <p className="text-sm text-muted-foreground">
                  {member.role}
                  {member.specialty && ` · ${member.specialty}`}
                  {member.email && ` · ${member.email}`}
                </p>
              </div>
              <div className="flex gap-2">
                {member.doctor_id && member.active && (
                  <Button variant="outline" size="sm" asChild>
                    <Link to={doctorSchedulePath(member.doctor_id)}>Weekly Schedule</Link>
                  </Button>
                )}
                {member.active && member.role !== 'Admin' && (
                  <Button variant="outline" size="sm" onClick={() => (setNotice(null), setTarget(member))}>
                    Deactivate
                  </Button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      <DeactivateDialog
        key={target?.id ?? 'none'}
        staff={target && { path: `/staff/${target.id}`, name: target.name, role: target.role }}
        onCancel={() => setTarget(null)}
        onDone={({ staff: member, cancelled }) => {
          setTarget(null)
          setNotice(
            `${member.name} is deactivated.` +
              (cancelled.count ? ` ${cancelled.count} upcoming appointment${cancelled.count === 1 ? ' was' : 's were'} cancelled by the Clinic.` : ''),
          )
          setVersion((v) => v + 1)
        }}
      />
    </section>
  )
}

type NewStaff = { role: 'Receptionist' | 'Doctor'; name: string; email: string; initial_password: string; specialty: string }

function NewStaffForm({ onCreated, onCancel }: { onCreated: (member: StaffMember) => void; onCancel: () => void }) {
  const [form, setForm] = useState<NewStaff>({ role: 'Receptionist', name: '', email: '', initial_password: '', specialty: '' })
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const set = (key: keyof NewStaff) => (event: { target: { value: string } }) => setForm((f) => ({ ...f, [key]: event.target.value }))
  const invalid = (key: keyof NewStaff) => ({ 'aria-invalid': Boolean(errors[key]) || undefined })
  const message = (key: keyof NewStaff) => errors[key] && <p className="text-sm text-destructive">{errors[key]}</p>

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setErrors({})
    setError(null)
    if (form.role === 'Doctor' && !form.specialty.trim()) {
      setErrors({ specialty: 'Enter the Doctor’s specialty.' })
      return
    }
    setBusy(true)
    try {
      onCreated(
        await api.post<StaffMember>('/staff', {
          ...form,
          specialty: form.role === 'Doctor' ? form.specialty : null,
        }),
      )
    } catch (err) {
      const byField = fieldErrors(err)
      if (Object.keys(byField).length) setErrors(byField)
      else setError(errorMessage(err) ?? 'Could not create the account. Try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="max-w-lg space-y-4 rounded-lg border bg-card p-4 sm:p-6" onSubmit={submit} noValidate>
      <h2 className="font-semibold">New Staff member</h2>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor="staff-role">Role</Label>
          <Select id="staff-role" value={form.role} onChange={set('role')}>
            <option>Receptionist</option>
            <option>Doctor</option>
          </Select>
        </div>
        {form.role === 'Doctor' && (
          <div className="space-y-1.5">
            <Label htmlFor="staff-specialty">Specialty</Label>
            <Input id="staff-specialty" placeholder="General Physician" value={form.specialty} onChange={set('specialty')} {...invalid('specialty')} />
            {message('specialty')}
          </div>
        )}
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="staff-name">Full name</Label>
        <Input id="staff-name" autoComplete="off" placeholder={form.role === 'Doctor' ? 'Dr. …' : ''} value={form.name} onChange={set('name')} {...invalid('name')} />
        {message('name')}
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="staff-email">Email (their sign-in)</Label>
        <Input id="staff-email" type="email" autoComplete="off" value={form.email} onChange={set('email')} {...invalid('email')} />
        {message('email')}
      </div>
      <div className="space-y-1.5">
        <Label htmlFor="staff-password">Initial password</Label>
        <Input
          id="staff-password"
          type="password"
          autoComplete="new-password"
          value={form.initial_password}
          onChange={set('initial_password')}
          {...invalid('initial_password')}
        />
        {message('initial_password') || (
          <p className="text-xs text-muted-foreground">At least 8 characters. Give it to them in person; they can change it later.</p>
        )}
      </div>
      {form.role === 'Doctor' && (
        <p className="text-sm text-muted-foreground">Set their Weekly Schedule next, so Patients can book them.</p>
      )}
      <FormError message={error} />
      <div className="flex gap-2">
        <Button type="submit" disabled={busy}>
          {busy && <Loader2 className="animate-spin" />}
          Create account
        </Button>
        <Button type="button" variant="ghost" disabled={busy} onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  )
}
