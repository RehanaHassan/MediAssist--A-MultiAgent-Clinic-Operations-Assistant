import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { Link } from 'react-router'
import { CalendarPlus, CheckCircle2, Loader2 } from 'lucide-react'

import { roleHome } from '@/auth/roles'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { StatusBadge } from '@/components/StatusBadge'
import { FormError } from '@/components/AuthLayout'
import { Button } from '@/components/ui/button'
import { api, errorMessage } from '@/lib/api'
import { canChange, formatLongDate, formatTime, isBefore, type Appointment, type Clinic } from '@/lib/clinic'

export const bookPath = `${roleHome.Patient}/book`

type Loaded = { clinic: Clinic; appointments: Appointment[] }

/** Story 17: upcoming and past Appointments, with Reschedule and Cancel (story 18). */
export function MyAppointmentsPage() {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [cancelling, setCancelling] = useState<Appointment | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [clinic, appointments] = await Promise.all([
        api.get<Clinic>('/clinic'),
        api.get<Appointment[]>('/appointments'),
      ])
      setLoaded({ clinic, appointments })
      setLoadError(null)
    } catch {
      setLoadError('Could not load your appointments. Refresh the page to try again.')
    }
  }, [])

  useEffect(() => {
    let current = true
    Promise.all([api.get<Clinic>('/clinic'), api.get<Appointment[]>('/appointments')]).then(
      ([clinic, appointments]) => current && setLoaded({ clinic, appointments }),
      () => current && setLoadError('Could not load your appointments. Refresh the page to try again.'),
    )
    return () => {
      current = false
    }
  }, [])

  const confirmCancel = async () => {
    if (!cancelling) return
    setBusy(true)
    setActionError(null)
    try {
      await api.post<Appointment>(`/appointments/${cancelling.id}/cancel`)
      setNotice(`Your appointment with ${cancelling.doctor_name} on ${formatLongDate(cancelling.slot_start)} is cancelled.`)
    } catch (error) {
      setActionError(errorMessage(error) ?? 'Could not cancel the appointment. Try again.')
    } finally {
      setCancelling(null)
      setBusy(false)
      void load()
    }
  }

  const now = loaded?.clinic.now ?? ''
  const upcoming = loaded?.appointments.filter((a) => isBefore(now, a.slot_start)) ?? []
  const past = (loaded?.appointments.filter((a) => !isBefore(now, a.slot_start)) ?? []).reverse()

  return (
    <section className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-2xl font-semibold tracking-tight">My appointments</h1>
          <p className="text-muted-foreground">Book, reschedule or cancel without the chat.</p>
        </div>
        <Button asChild>
          <Link to={bookPath}>
            <CalendarPlus /> Book an appointment
          </Link>
        </Button>
      </div>

      {notice && (
        <p role="status" className="flex items-start gap-2 rounded-md border border-primary/30 bg-primary/5 px-3 py-2 text-sm">
          <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-primary" /> {notice}
        </p>
      )}
      <FormError message={actionError ?? loadError} />

      {!loaded && !loadError && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}

      {loaded && (
        <>
          <AppointmentList
            title="Upcoming"
            appointments={upcoming}
            empty={
              <>
                No upcoming appointments.{' '}
                <Link to={bookPath} className="text-primary underline-offset-4 hover:underline">
                  Book one
                </Link>
                .
              </>
            }
            now={now}
            onCancel={setCancelling}
          />
          <AppointmentList title="Past" appointments={past} empty="No past appointments yet." now={now} />
        </>
      )}

      <ConfirmDialog
        open={cancelling !== null}
        title="Cancel this appointment?"
        confirmLabel="Cancel appointment"
        cancelLabel="Keep it"
        destructive
        busy={busy}
        onConfirm={() => void confirmCancel()}
        onCancel={() => setCancelling(null)}
      >
        {cancelling && (
          <>
            <p>
              <span className="font-medium">{cancelling.doctor_name}</span> ({cancelling.specialty})
            </p>
            <p>
              {formatLongDate(cancelling.slot_start)} at {formatTime(cancelling.slot_start)}
            </p>
            <p className="text-muted-foreground">The Slot is freed for someone else.</p>
          </>
        )}
      </ConfirmDialog>
    </section>
  )
}

function AppointmentList({
  title,
  appointments,
  empty,
  now,
  onCancel,
}: {
  title: string
  appointments: Appointment[]
  empty: ReactNode
  now: string
  onCancel?: (appointment: Appointment) => void
}) {
  return (
    <div className="space-y-3">
      <h2 className="text-lg font-semibold">{title}</h2>
      {appointments.length === 0 ? (
        <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul className="space-y-3">
          {appointments.map((appointment) => (
            <li
              key={appointment.id}
              className="flex flex-col gap-3 rounded-lg border bg-card p-4 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{appointment.doctor_name}</span>
                  <StatusBadge status={appointment.status} cancelledBy={appointment.cancelled_by} />
                </div>
                <p className="text-sm text-muted-foreground">{appointment.specialty}</p>
                <p className="text-sm">
                  {formatLongDate(appointment.slot_start)} · {formatTime(appointment.slot_start)}
                </p>
              </div>
              {onCancel && canChange(appointment, now) && (
                <div className="flex gap-2">
                  <Button asChild variant="outline" size="sm">
                    <Link to={`${bookPath}?reschedule=${appointment.id}`}>Reschedule</Link>
                  </Button>
                  <Button variant="outline" size="sm" onClick={() => onCancel(appointment)}>
                    Cancel
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
