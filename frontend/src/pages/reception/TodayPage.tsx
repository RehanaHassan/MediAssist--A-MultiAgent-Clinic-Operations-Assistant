import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router'
import { CalendarPlus, Loader2, Phone } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { StatusBadge } from '@/components/StatusBadge'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { api, errorMessage } from '@/lib/api'
import { canChange, formatLongDate, formatTime, isBefore, type Appointment, type Clinic, type Doctor } from '@/lib/clinic'
import { formatPhone } from '@/lib/patients'
import { receptionPaths } from '@/pages/reception/paths'

type Action = { kind: 'cancel' | 'no-show'; appointment: Appointment }

/** Story 37: every Doctor's Appointments today, with Book, Reschedule, Cancel and No-show. */
export function TodayPage() {
  const [clinic, setClinic] = useState<Clinic | null>(null)
  const [doctors, setDoctors] = useState<Doctor[]>([])
  const [appointments, setAppointments] = useState<Appointment[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [doctorId, setDoctorId] = useState('all')
  const [version, setVersion] = useState(0)

  const [action, setAction] = useState<Action | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    api.get<Clinic>('/clinic').then(
      (c) =>
        Promise.all([api.get<Doctor[]>('/doctors'), api.get<Appointment[]>(`/appointments?date_from=${c.today}&date_to=${c.today}`)]).then(
          ([ds, list]) => {
            if (!current) return
            setClinic(c)
            setDoctors(ds)
            setAppointments(list)
            setLoadError(null)
          },
        ),
      () => current && setLoadError("Could not load today's appointments. Refresh the page to try again."),
    ).catch(() => current && setLoadError("Could not load today's appointments. Refresh the page to try again."))
    return () => {
      current = false
    }
  }, [version])

  // Keep the Clinic's clock (and so the No-show buttons) current while the desk is open.
  useEffect(() => {
    const timer = setInterval(() => setVersion((v) => v + 1), 60_000)
    return () => clearInterval(timer)
  }, [])

  const closeDialog = useCallback(() => setAction(null), [])

  const run = async () => {
    if (!action) return
    const { kind, appointment } = action
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await api.post<Appointment>(`/appointments/${appointment.id}/${kind}`)
      setNotice(
        kind === 'cancel'
          ? `Cancelled ${appointment.patient_name}'s ${formatTime(appointment.slot_start)} appointment with ${appointment.doctor_name}.`
          : `Marked ${appointment.patient_name} as a No-show for ${formatTime(appointment.slot_start)}.`,
      )
      setVersion((v) => v + 1)
    } catch (err) {
      setError(errorMessage(err) ?? 'Something went wrong. Nothing was changed; try again.')
    } finally {
      setBusy(false)
      setAction(null)
    }
  }

  const shown = (appointments ?? []).filter((a) => doctorId === 'all' || String(a.doctor_id) === doctorId)
  const counts = shown.reduce<Record<string, number>>((acc, a) => ({ ...acc, [a.status]: (acc[a.status] ?? 0) + 1 }), {})

  return (
    <section className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="space-y-1">
          <h1 className="text-2xl font-semibold tracking-tight">Today's appointments</h1>
          <p className="text-muted-foreground">{clinic ? formatLongDate(clinic.today) : ' '}</p>
        </div>
        <Button asChild>
          <Link to={receptionPaths.calendar}>
            <CalendarPlus /> Book an appointment
          </Link>
        </Button>
      </div>

      <FormError message={loadError} />
      {notice && (
        <p role="status" className="rounded-md border border-primary/30 bg-primary/10 px-3 py-2 text-sm text-primary">
          {notice}
        </p>
      )}
      <FormError message={error} />

      {!appointments && !loadError && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}

      {clinic && appointments && (
        <>
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <Select aria-label="Doctor" className="w-auto" value={doctorId} onChange={(e) => setDoctorId(e.target.value)}>
              <option value="all">All Doctors</option>
              {doctors.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}
                </option>
              ))}
            </Select>
            <span className="text-muted-foreground">
              {shown.length} appointment{shown.length === 1 ? '' : 's'}
              {Object.entries(counts).map(([status, n]) => ` · ${n} ${status}`)}
            </span>
          </div>

          {shown.length === 0 ? (
            <p className="rounded-lg border bg-card p-6 text-center text-muted-foreground">No appointments today.</p>
          ) : (
            <ul className="divide-y rounded-lg border bg-card">
              {shown.map((a) => {
                const changeable = canChange(a, clinic.now)
                const slotPassed = !isBefore(clinic.now, a.slot_end)
                return (
                  <li key={a.id} className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center">
                    <div className="w-20 shrink-0 font-medium tabular-nums">{formatTime(a.slot_start)}</div>
                    <div className="min-w-0 flex-1 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium">{a.patient_name}</span>
                        <StatusBadge status={a.status} cancelledBy={a.cancelled_by} />
                      </div>
                      <div className="text-sm text-muted-foreground">
                        {a.doctor_name} · {a.specialty}
                        {a.patient_phone && (
                          <a className="ml-2 inline-flex items-center gap-1 hover:text-foreground" href={`tel:${a.patient_phone}`}>
                            <Phone className="size-3" /> {formatPhone(a.patient_phone)}
                          </a>
                        )}
                      </div>
                    </div>
                    {a.status === 'Booked' && (
                      <div className="flex flex-wrap gap-2">
                        {changeable && (
                          <>
                            <Button variant="outline" size="sm" asChild>
                              <Link to={`${receptionPaths.calendar}?reschedule=${a.id}`}>Reschedule</Link>
                            </Button>
                            <Button variant="outline" size="sm" onClick={() => (setNotice(null), setAction({ kind: 'cancel', appointment: a }))}>
                              Cancel
                            </Button>
                          </>
                        )}
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={!slotPassed}
                          title={slotPassed ? undefined : `Available after ${formatTime(a.slot_end)}, once the Slot has passed`}
                          onClick={() => (setNotice(null), setAction({ kind: 'no-show', appointment: a }))}
                        >
                          Mark No-show
                        </Button>
                      </div>
                    )}
                  </li>
                )
              })}
            </ul>
          )}
        </>
      )}

      <ConfirmDialog
        open={action !== null}
        title={action?.kind === 'cancel' ? 'Cancel this appointment?' : 'Mark as No-show?'}
        confirmLabel={action?.kind === 'cancel' ? 'Cancel appointment' : 'Mark No-show'}
        cancelLabel={action?.kind === 'cancel' ? 'Keep it' : 'Go back'}
        destructive={action?.kind === 'cancel'}
        busy={busy}
        onConfirm={() => void run()}
        onCancel={closeDialog}
      >
        {action && (
          <>
            <p>
              <span className="font-medium">{action.appointment.patient_name}</span> with {action.appointment.doctor_name}
            </p>
            <p>
              {formatLongDate(action.appointment.slot_start)} at {formatTime(action.appointment.slot_start)}
            </p>
            <p className="text-muted-foreground">
              {action.kind === 'cancel'
                ? 'It shows as Cancelled by the Clinic, the Slot is freed, and the Patient is emailed if they gave an email.'
                : 'This records that the Patient did not come. It cannot be undone.'}
            </p>
          </>
        )}
      </ConfirmDialog>
    </section>
  )
}
