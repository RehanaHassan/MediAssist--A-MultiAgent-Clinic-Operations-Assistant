import { useEffect, useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { ArrowLeft, History, Loader2 } from 'lucide-react'

import { roleHome } from '@/auth/roles'
import { FormError } from '@/components/AuthLayout'
import { StatusBadge } from '@/components/StatusBadge'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { api, errorMessage } from '@/lib/api'
import { formatLongDate, formatTime, type Appointment } from '@/lib/clinic'
import { doctorPaths, emptySoap, soapSections, type SavedVisitNote, type SoapForm } from '@/lib/visitNotes'

/** Write and save the Visit Note for one of the Doctor's own Booked Appointments.
 * Saving marks the Appointment Completed; it cannot be saved twice. (MA-23 adds the AI draft.) */
export function VisitNotePage() {
  const appointmentId = Number(useParams().appointmentId)
  const navigate = useNavigate()
  const [appointment, setAppointment] = useState<Appointment | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [form, setForm] = useState<SoapForm>(emptySoap)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let current = true
    api.get<Appointment>(`/appointments/${appointmentId}`).then(
      (a) => current && setAppointment(a),
      () => current && setLoadError('Could not load the appointment.'),
    )
    return () => {
      current = false
    }
  }, [appointmentId])

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (!form.plan.trim()) {
      setError('Write the Plan: it is what the Patient sees.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const saved = await api.post<SavedVisitNote>(`/appointments/${appointmentId}/visit-note`, form)
      void navigate(roleHome.Doctor, {
        state: { notice: `Visit Note saved. ${saved.appointment.patient_name}'s appointment is Completed.` },
      })
    } catch (err) {
      setError(errorMessage(err) ?? 'Could not save the Visit Note. Nothing was changed; try again.')
      setBusy(false)
    }
  }

  return (
    <section className="mx-auto max-w-2xl space-y-6">
      <Button variant="ghost" size="sm" asChild>
        <Link to={roleHome.Doctor}>
          <ArrowLeft /> My day
        </Link>
      </Button>

      <FormError message={loadError} />
      {!appointment && !loadError && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}

      {appointment && (
        <>
          <div className="space-y-1">
            <h1 className="text-2xl font-semibold tracking-tight">Visit Note</h1>
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{appointment.patient_name}</span>
              <StatusBadge status={appointment.status} cancelledBy={appointment.cancelled_by} />
              <Button variant="link" size="sm" className="h-auto p-0" asChild>
                <Link to={doctorPaths.patientHistory(appointment.patient_id)}>
                  <History /> History
                </Link>
              </Button>
            </div>
            <p className="text-sm text-muted-foreground">
              {formatLongDate(appointment.slot_start)} at {formatTime(appointment.slot_start)}
            </p>
          </div>

          {appointment.status !== 'Booked' ? (
            <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
              Only Booked appointments take a Visit Note. This one is {appointment.status}.
            </p>
          ) : (
            <form className="space-y-4" onSubmit={submit} noValidate>
              {soapSections.map(({ key, label, hint }) => (
                <div key={key} className="space-y-1.5">
                  <Label htmlFor={`soap-${key}`}>{label}</Label>
                  <p className="text-xs text-muted-foreground">{hint}</p>
                  <Textarea
                    id={`soap-${key}`}
                    rows={key === 'plan' ? 4 : 3}
                    maxLength={5000}
                    value={form[key]}
                    onChange={(e) => setForm({ ...form, [key]: e.target.value })}
                  />
                </div>
              ))}
              <FormError message={error} />
              <p className="text-sm text-muted-foreground">
                Saving approves the note under your name and marks the appointment Completed. It cannot be edited after.
              </p>
              <Button type="submit" disabled={busy}>
                {busy && <Loader2 className="animate-spin" />}
                Save Visit Note
              </Button>
            </form>
          )}
        </>
      )}
    </section>
  )
}
