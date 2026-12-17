import { useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { Loader2, Plus } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { DeactivateDialog } from '@/components/DeactivateDialog'
import { ScheduleEditor } from '@/components/ScheduleEditor'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { api, errorMessage, fieldErrors } from '@/lib/api'
import { doctorSchedulePath, fromDraft, scheduleProblem, scheduleSummary, type AdminDoctor, type DraftBlock } from '@/lib/staff'
import { cn } from '@/lib/utils'

/** Stories 53 and 56: the Clinic's Doctors. Add one (with a sign-in and Weekly
 * Schedule), edit their name and specialty, and deactivate them. */
export function DoctorsPage() {
  const [doctors, setDoctors] = useState<AdminDoctor[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [version, setVersion] = useState(0)
  const [adding, setAdding] = useState(false)
  const [editing, setEditing] = useState<number | null>(null)
  const [target, setTarget] = useState<AdminDoctor | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    api.get<AdminDoctor[]>('/doctors').then(
      (list) => current && setDoctors(list),
      () => current && setError('Could not load the Doctors. Refresh the page to try again.'),
    )
    return () => {
      current = false
    }
  }, [version])

  const reload = (message: string) => {
    setNotice(message)
    setVersion((v) => v + 1)
  }

  return (
    <section className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-2xl font-semibold tracking-tight">Doctors</h1>
          <p className="text-muted-foreground">Patients can book a Doctor in the hours of their Weekly Schedule.</p>
        </div>
        {!adding && (
          <Button onClick={() => (setAdding(true), setNotice(null))}>
            <Plus /> Add Doctor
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
        <NewDoctorForm
          onCancel={() => setAdding(false)}
          onCreated={(doctor) => {
            setAdding(false)
            reload(
              `${doctor.name} is added. They sign in as ${doctor.email} with the password you set` +
                (doctor.schedule.length ? ', and Patients can book them now.' : '. Set their Weekly Schedule so Patients can book them.'),
            )
          }}
        />
      )}

      {!doctors && !error && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}
      {doctors?.length === 0 && <p className="text-muted-foreground">No Doctors yet.</p>}
      {doctors && doctors.length > 0 && (
        <ul className="divide-y rounded-lg border bg-card">
          {doctors.map((doctor) => (
            <li key={doctor.id} className={cn('p-4', !doctor.active && 'opacity-60')}>
              {editing === doctor.id ? (
                <EditDoctorForm
                  doctor={doctor}
                  onCancel={() => setEditing(null)}
                  onSaved={(saved) => {
                    setEditing(null)
                    reload(`${saved.name} is saved.`)
                  }}
                />
              ) : (
                <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                  <div className="min-w-0 flex-1">
                    <p className="font-medium">
                      {doctor.name}
                      {!doctor.active && (
                        <span className="ml-2 rounded-full bg-muted px-2 py-0.5 text-xs font-normal text-muted-foreground">Deactivated</span>
                      )}
                    </p>
                    <p className="text-sm text-muted-foreground">{doctor.specialty}</p>
                    <p className="text-sm text-muted-foreground">{scheduleSummary(doctor.schedule)}</p>
                  </div>
                  {doctor.active && (
                    <div className="flex flex-wrap gap-2">
                      <Button variant="outline" size="sm" asChild>
                        <Link to={doctorSchedulePath(doctor.id)}>Weekly Schedule</Link>
                      </Button>
                      <Button variant="outline" size="sm" onClick={() => (setNotice(null), setEditing(doctor.id))}>
                        Edit
                      </Button>
                      <Button variant="outline" size="sm" onClick={() => (setNotice(null), setTarget(doctor))}>
                        Deactivate
                      </Button>
                    </div>
                  )}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      <DeactivateDialog
        key={target?.id ?? 'none'}
        staff={target && { path: `/doctors/${target.id}`, name: target.name, role: 'Doctor' }}
        onCancel={() => setTarget(null)}
        onDone={({ staff, cancelled }) => {
          setTarget(null)
          reload(
            `${staff.name} is deactivated and can no longer be booked.` +
              (cancelled.count
                ? ` ${cancelled.count} upcoming appointment${cancelled.count === 1 ? ' was' : 's were'} cancelled by the Clinic.`
                : ''),
          )
        }}
      />
    </section>
  )
}

type NewDoctor = { name: string; specialty: string; email: string; initial_password: string }

function NewDoctorForm({ onCreated, onCancel }: { onCreated: (doctor: AdminDoctor) => void; onCancel: () => void }) {
  const [form, setForm] = useState<NewDoctor>({ name: '', specialty: '', email: '', initial_password: '' })
  const [blocks, setBlocks] = useState<DraftBlock[]>([])
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const field = (key: keyof NewDoctor, label: string, props: React.ComponentProps<typeof Input> = {}, hint?: string) => (
    <div className="space-y-1.5">
      <Label htmlFor={`doctor-${key}`}>{label}</Label>
      <Input
        id={`doctor-${key}`}
        autoComplete="off"
        value={form[key]}
        onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))}
        aria-invalid={Boolean(errors[key]) || undefined}
        {...props}
      />
      {errors[key] ? (
        <p className="text-sm text-destructive">{errors[key]}</p>
      ) : (
        hint && <p className="text-xs text-muted-foreground">{hint}</p>
      )}
    </div>
  )

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setErrors({})
    setError(null)
    const problem = scheduleProblem(blocks)
    if (problem) return setError(problem)
    setBusy(true)
    try {
      onCreated(await api.post<AdminDoctor>('/doctors', { ...form, schedule: fromDraft(blocks) }))
    } catch (err) {
      const byField = fieldErrors(err)
      if (Object.keys(byField).length) setErrors(byField)
      else setError(errorMessage(err) ?? 'Could not add the Doctor. Try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="space-y-4 rounded-lg border bg-card p-4 sm:p-6" onSubmit={submit} noValidate>
      <h2 className="font-semibold">New Doctor</h2>
      <div className="grid gap-4 sm:grid-cols-2">
        {field('name', 'Full name', { placeholder: 'Dr. …' })}
        {field('specialty', 'Specialty', { placeholder: 'General Physician' })}
        {field('email', 'Email (their sign-in)', { type: 'email' })}
        {field(
          'initial_password',
          'Initial password',
          { type: 'password', autoComplete: 'new-password' },
          'At least 8 characters. Give it to them in person; they can change it later.',
        )}
      </div>
      <div className="space-y-2">
        <h3 className="text-sm font-medium">Weekly Schedule</h3>
        <ScheduleEditor blocks={blocks} onChange={setBlocks} disabled={busy} />
      </div>
      <FormError message={error} />
      <div className="flex gap-2">
        <Button type="submit" disabled={busy}>
          {busy && <Loader2 className="animate-spin" />}
          Add Doctor
        </Button>
        <Button type="button" variant="ghost" disabled={busy} onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  )
}

function EditDoctorForm({
  doctor,
  onSaved,
  onCancel,
}: {
  doctor: AdminDoctor
  onSaved: (doctor: AdminDoctor) => void
  onCancel: () => void
}) {
  const [name, setName] = useState(doctor.name)
  const [specialty, setSpecialty] = useState(doctor.specialty)
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setErrors({})
    setError(null)
    setBusy(true)
    try {
      onSaved(await api.put<AdminDoctor>(`/doctors/${doctor.id}`, { name, specialty }))
    } catch (err) {
      const byField = fieldErrors(err)
      if (Object.keys(byField).length) setErrors(byField)
      else setError(errorMessage(err) ?? 'Could not save. Try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="space-y-3" onSubmit={submit} noValidate>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor={`edit-name-${doctor.id}`}>Full name</Label>
          <Input id={`edit-name-${doctor.id}`} value={name} onChange={(e) => setName(e.target.value)} aria-invalid={Boolean(errors.name) || undefined} />
          {errors.name && <p className="text-sm text-destructive">{errors.name}</p>}
        </div>
        <div className="space-y-1.5">
          <Label htmlFor={`edit-specialty-${doctor.id}`}>Specialty</Label>
          <Input
            id={`edit-specialty-${doctor.id}`}
            value={specialty}
            onChange={(e) => setSpecialty(e.target.value)}
            aria-invalid={Boolean(errors.specialty) || undefined}
          />
          {errors.specialty && <p className="text-sm text-destructive">{errors.specialty}</p>}
        </div>
      </div>
      <FormError message={error} />
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={busy}>
          {busy && <Loader2 className="animate-spin" />}
          Save
        </Button>
        <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  )
}
