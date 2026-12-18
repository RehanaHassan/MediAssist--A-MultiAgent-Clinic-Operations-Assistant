import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { ChevronLeft, ChevronRight, Loader2 } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { PatientLine, PatientPicker } from '@/components/PatientPicker'
import { StatusBadge } from '@/components/StatusBadge'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { api, errorCode, errorMessage } from '@/lib/api'
import {
  dateOf,
  formatLongDate,
  formatShortDay,
  formatTime,
  nextDays,
  type Appointment,
  type Clinic,
  type Doctor,
  type Slot,
  type Slots,
} from '@/lib/clinic'
import type { Patient } from '@/lib/patients'
import { cn } from '@/lib/utils'
import { receptionPaths } from '@/pages/reception/paths'

type View = 'day' | 'week'

/** What a click on a free Slot does: book for a Patient, move an Appointment, or rebook one the Clinic cancelled. */
type Mode =
  | { kind: 'book'; patient: Patient | null }
  | { kind: 'reschedule'; appointment: Appointment }
  | { kind: 'rebook'; appointment: Appointment; patient: Patient }

type Data = { key: string; appointments: Appointment[]; slots: Map<number, Slot[]> }

/** Refusals that mean "this Slot is no longer free": reload and choose again. */
const STALE_SLOT = new Set(['slot_taken', 'slot_in_past', 'slot_too_far_ahead', 'outside_schedule', 'doctor_on_leave'])

const DOCTOR_COLOURS = ['bg-sky-500', 'bg-rose-500', 'bg-amber-500', 'bg-emerald-500', 'bg-violet-500', 'bg-slate-500']

/** Monday of the week holding `day` ("2026-12-17" -> "2026-12-14"). */
function mondayOf(day: string): string {
  const [y, m, d] = day.split('-').map(Number)
  const weekday = (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7
  return shiftDays(day, -weekday)
}

function shiftDays(day: string, by: number): string {
  const [y, m, d] = day.split('-').map(Number)
  return new Date(Date.UTC(y, m - 1, d + by)).toISOString().slice(0, 10)
}

const timeOf = (iso: string) => iso.slice(11, 16)

/**
 * Story 39 (and 40, 43 on screen): every Doctor's free Slots and Appointments by day
 * or week, filtered by Doctor. A click on a free Slot books it for any Patient (found
 * by search or registered as a Walk-in on the spot). ?reschedule=<id> moves that
 * Appointment, ?rebook=<id> books again for a Patient whose Appointment the Clinic
 * cancelled, and ?patient=<id> books for a chosen Patient.
 */
export function CalendarPage() {
  const [params, setParams] = useSearchParams()
  const rescheduleId = params.get('reschedule')
  const rebookId = params.get('rebook')
  const patientId = params.get('patient')

  const [clinic, setClinic] = useState<Clinic | null>(null)
  const [doctors, setDoctors] = useState<Doctor[] | null>(null)
  const [mode, setMode] = useState<Mode>({ kind: 'book', patient: null })
  const [loadError, setLoadError] = useState<string | null>(null)

  const [view, setView] = useState<View>('day')
  const [anchor, setAnchor] = useState<string | null>(null)
  const [doctorFilter, setDoctorFilter] = useState('all')
  const [version, setVersion] = useState(0)
  const [data, setData] = useState<Data | null>(null)

  const [target, setTarget] = useState<{ doctor: Doctor; slot: Slot } | null>(null)
  const [picked, setPicked] = useState<Patient | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Clinic, Doctors, and whatever the link asks for.
  useEffect(() => {
    let current = true
    const loadMode = async (): Promise<Mode> => {
      if (rescheduleId) return { kind: 'reschedule', appointment: await api.get<Appointment>(`/appointments/${rescheduleId}`) }
      if (rebookId) {
        const appointment = await api.get<Appointment>(`/appointments/${rebookId}`)
        return { kind: 'rebook', appointment, patient: await api.get<Patient>(`/patients/${appointment.patient_id}`) }
      }
      return { kind: 'book', patient: patientId ? await api.get<Patient>(`/patients/${patientId}`) : null }
    }
    Promise.all([api.get<Clinic>('/clinic'), api.get<Doctor[]>('/doctors'), loadMode()]).then(
      ([c, ds, m]) => {
        if (!current) return
        setClinic(c)
        setDoctors(ds)
        setMode(m)
        setAnchor((a) => a ?? c.today)
        if (m.kind !== 'book') setDoctorFilter(String(m.appointment.doctor_id))
      },
      () => current && setLoadError('Could not load the Clinic Calendar. Refresh the page to try again.'),
    )
    return () => {
      current = false
    }
  }, [rescheduleId, rebookId, patientId])

  const locked = mode.kind !== 'book'
  const visibleDoctors = useMemo(
    () => (doctors ?? []).filter((d) => doctorFilter === 'all' || String(d.id) === doctorFilter),
    [doctors, doctorFilter],
  )
  const days = anchor ? (view === 'day' ? [anchor] : nextDays(mondayOf(anchor), 7)) : []
  const from = days[0]
  const to = days[days.length - 1]
  const key = `${from}|${to}|${visibleDoctors.map((d) => d.id).join(',')}|${version}`

  // Appointments and free Slots for the days on screen.
  useEffect(() => {
    if (!from || visibleDoctors.length === 0) return
    let current = true
    const doctorParam = visibleDoctors.length === 1 ? `&doctor_id=${visibleDoctors[0].id}` : ''
    Promise.all([
      api.get<Appointment[]>(`/appointments?date_from=${from}&date_to=${to}${doctorParam}`),
      Promise.all(visibleDoctors.map((d) => api.get<Slots>(`/slots?doctor_id=${d.id}&from=${from}&to=${to}`))),
    ]).then(
      ([appointments, slotLists]) => {
        if (!current) return
        setData({
          key,
          appointments: appointments.filter((a) => a.status !== 'Cancelled'),
          slots: new Map(slotLists.map((s) => [s.doctor_id, s.slots])),
        })
      },
      () => current && setLoadError('Could not load the calendar. Try again.'),
    )
    return () => {
      current = false
    }
  }, [key, from, to, visibleDoctors])

  const ready = data !== null && data.key === key

  const openSlot = (doctor: Doctor, slot: Slot) => {
    setError(null)
    setNotice(null)
    setPicked(mode.kind === 'book' ? mode.patient : null)
    setTarget({ doctor, slot })
  }
  const closeDialog = useCallback(() => {
    setError(null)
    setTarget(null)
  }, [])
  // A refusal was about the Patient picked before; it is stale once the pick changes.
  const pickPatient = (patient: Patient | null) => {
    setError(null)
    setPicked(patient)
  }

  const patientFor = mode.kind === 'rebook' ? mode.patient : picked
  const confirm = async () => {
    if (!target) return
    setBusy(true)
    setError(null)
    try {
      if (mode.kind === 'reschedule') {
        const moved = await api.post<Appointment>(`/appointments/${mode.appointment.id}/reschedule`, {
          new_slot_start: target.slot.start,
        })
        setNotice(`Moved ${moved.patient_name} to ${formatLongDate(moved.slot_start)} at ${formatTime(moved.slot_start)}.`)
        setParams({})
      } else if (patientFor) {
        const booked = await api.post<Appointment>('/appointments', {
          doctor_id: target.doctor.id,
          slot_start: target.slot.start,
          patient_id: patientFor.id,
        })
        setNotice(
          `Booked ${booked.patient_name} with ${booked.doctor_name} on ${formatLongDate(booked.slot_start)} at ${formatTime(booked.slot_start)}.`,
        )
        if (mode.kind === 'rebook') setParams({})
      }
      setTarget(null)
      setVersion((v) => v + 1)
    } catch (err) {
      setError(errorMessage(err) ?? 'Something went wrong. Nothing was changed; try again.')
      if (STALE_SLOT.has(errorCode(err) ?? '')) {
        setTarget(null)
        setVersion((v) => v + 1)
      }
    } finally {
      setBusy(false)
    }
  }

  const colour = (doctorId: number) =>
    DOCTOR_COLOURS[(doctors ?? []).findIndex((d) => d.id === doctorId) % DOCTOR_COLOURS.length]
  const move = (direction: -1 | 1) => anchor && setAnchor(shiftDays(anchor, direction * (view === 'day' ? 1 : 7)))

  return (
    <section className="space-y-5">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Clinic Calendar</h1>
        <p className="text-muted-foreground">Click a free Slot to book it.</p>
      </div>

      {mode.kind !== 'book' && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary/30 bg-primary/5 p-3 text-sm">
          <span>
            {mode.kind === 'reschedule' ? 'Moving' : 'Rebooking'}{' '}
            <span className="font-medium">{mode.appointment.patient_name}</span> with {mode.appointment.doctor_name}
            {mode.kind === 'reschedule' &&
              ` (now ${formatShortDay(mode.appointment.slot_start)} at ${formatTime(mode.appointment.slot_start)})`}
            . Choose a free Slot.
          </span>
          <Button variant="ghost" size="sm" onClick={() => setParams({})}>
            Stop
          </Button>
        </div>
      )}
      {mode.kind === 'book' && mode.patient && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-primary/30 bg-primary/5 p-3 text-sm">
          <span>
            Booking for <span className="font-medium">{mode.patient.name}</span>. Choose a free Slot.
          </span>
          <Button variant="ghost" size="sm" onClick={() => setParams({})}>
            Any Patient
          </Button>
        </div>
      )}

      {notice && (
        <p role="status" className="rounded-md border border-primary/30 bg-primary/10 px-3 py-2 text-sm text-primary">
          {notice}{' '}
          <Link to={receptionPaths.today} className="underline">
            Today's appointments
          </Link>
        </p>
      )}
      <FormError message={loadError} />
      {!target && <FormError message={error} />}

      {clinic && doctors && anchor && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center rounded-md border">
              <Button variant="ghost" size="icon" aria-label={view === 'day' ? 'Previous day' : 'Previous week'} onClick={() => move(-1)}>
                <ChevronLeft />
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setAnchor(clinic.today)}>
                Today
              </Button>
              <Button variant="ghost" size="icon" aria-label={view === 'day' ? 'Next day' : 'Next week'} onClick={() => move(1)}>
                <ChevronRight />
              </Button>
            </div>
            <div className="flex rounded-md border p-0.5" role="group" aria-label="View">
              {(['day', 'week'] as const).map((v) => (
                <Button key={v} size="sm" variant={view === v ? 'default' : 'ghost'} aria-pressed={view === v} onClick={() => setView(v)}>
                  {v === 'day' ? 'Day' : 'Week'}
                </Button>
              ))}
            </div>
            <Select
              aria-label="Doctor"
              className="w-auto"
              value={doctorFilter}
              disabled={locked}
              onChange={(e) => setDoctorFilter(e.target.value)}
            >
              <option value="all">All Doctors</option>
              {doctors.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name} · {d.specialty}
                </option>
              ))}
            </Select>
            <span className="text-sm font-medium">
              {view === 'day' ? formatLongDate(anchor) : `${formatShortDay(from)} – ${formatShortDay(to)}`}
            </span>
          </div>

          {!ready ? (
            <p className="text-sm text-muted-foreground">
              <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
            </p>
          ) : view === 'day' ? (
            <DayGrid day={anchor} doctors={visibleDoctors} data={data} onSlot={openSlot} />
          ) : (
            <WeekGrid
              days={days}
              today={clinic.today}
              doctors={visibleDoctors}
              data={data}
              colour={colour}
              showDoctor={visibleDoctors.length > 1}
              onSlot={openSlot}
              onDay={(d) => (setAnchor(d), setView('day'))}
            />
          )}
          <p className="text-xs text-muted-foreground">
            Free Slots come from each Doctor's Weekly Schedule, minus Leave and bookings; only the next{' '}
            {clinic.booking_window_days} days can be booked. Cancelled appointments are not shown here.
          </p>
        </>
      )}

      <ConfirmDialog
        open={target !== null}
        wide={mode.kind === 'book' && !mode.patient}
        title={mode.kind === 'reschedule' ? 'Move this appointment?' : 'Book this Slot?'}
        confirmLabel={mode.kind === 'reschedule' ? 'Confirm new time' : 'Confirm booking'}
        confirmDisabled={mode.kind !== 'reschedule' && !patientFor}
        busy={busy}
        onConfirm={() => void confirm()}
        onCancel={closeDialog}
      >
        {target && (
          <>
            <p>
              <span className="font-medium">{target.doctor.name}</span> ({target.doctor.specialty})
            </p>
            {mode.kind === 'reschedule' && (
              <p className="text-muted-foreground line-through">
                {formatLongDate(mode.appointment.slot_start)} at {formatTime(mode.appointment.slot_start)}
              </p>
            )}
            <p className="font-medium">
              {formatLongDate(target.slot.start)} at {formatTime(target.slot.start)}
            </p>
            {mode.kind === 'reschedule' && <p>Patient: {mode.appointment.patient_name}</p>}
            {mode.kind === 'rebook' && <PatientLine patient={mode.patient} className="rounded-lg border bg-muted/40 p-3" />}
            {mode.kind === 'book' && (
              <div className="space-y-2 pt-1">
                <p className="font-medium">Patient</p>
                <PatientPicker selected={picked} onSelect={pickPatient} />
              </div>
            )}
            <FormError message={error} />
          </>
        )}
      </ConfirmDialog>
    </section>
  )
}

type SlotHandler = (doctor: Doctor, slot: Slot) => void

function DayGrid({ day, doctors, data, onSlot }: { day: string; doctors: Doctor[]; data: Data; onSlot: SlotHandler }) {
  const appointments = data.appointments.filter((a) => dateOf(a.slot_start) === day)
  const times = [
    ...new Set([
      ...doctors.flatMap((d) => (data.slots.get(d.id) ?? []).filter((s) => dateOf(s.start) === day).map((s) => timeOf(s.start))),
      ...appointments.map((a) => timeOf(a.slot_start)),
    ]),
  ].sort()

  if (times.length === 0) {
    return <p className="rounded-lg border bg-card p-6 text-center text-muted-foreground">No free Slots or appointments on this day.</p>
  }

  return (
    <div className="overflow-x-auto rounded-lg border bg-card">
      <table className="w-full min-w-max border-collapse text-sm">
        <thead>
          <tr className="border-b bg-muted/40">
            <th className="sticky left-0 w-20 bg-muted/40 px-3 py-2 text-left font-medium">Time</th>
            {doctors.map((d) => (
              <th key={d.id} className="min-w-44 px-3 py-2 text-left font-medium">
                {d.name}
                <span className="block text-xs font-normal text-muted-foreground">{d.specialty}</span>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {times.map((t) => (
            <tr key={t} className="border-b last:border-0">
              <th scope="row" className="sticky left-0 bg-card px-3 py-1.5 text-left font-normal whitespace-nowrap tabular-nums text-muted-foreground">
                {formatTime(`${day}T${t}:00`)}
              </th>
              {doctors.map((d) => {
                const appointment = appointments.find((a) => a.doctor_id === d.id && timeOf(a.slot_start) === t)
                const slot = (data.slots.get(d.id) ?? []).find((s) => s.start === `${day}T${t}:00`)
                return (
                  <td key={d.id} className="px-2 py-1">
                    {appointment ? (
                      <div className="flex items-center justify-between gap-2 rounded-md bg-primary/5 px-2 py-1">
                        <span className="truncate">{appointment.patient_name}</span>
                        <StatusBadge status={appointment.status} />
                      </div>
                    ) : slot ? (
                      <button
                        type="button"
                        onClick={() => onSlot(d, slot)}
                        aria-label={`Book ${d.name} at ${formatTime(slot.start)}`}
                        className="w-full rounded-md border border-dashed border-primary/40 px-2 py-1 text-left text-primary hover:bg-primary/10"
                      >
                        Free
                      </button>
                    ) : null}
                  </td>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function WeekGrid({
  days,
  today,
  doctors,
  data,
  colour,
  showDoctor,
  onSlot,
  onDay,
}: {
  days: string[]
  today: string
  doctors: Doctor[]
  data: Data
  colour: (doctorId: number) => string
  showDoctor: boolean
  onSlot: SlotHandler
  onDay: (day: string) => void
}) {
  return (
    <div className="overflow-x-auto">
      <div className="grid min-w-[56rem] grid-cols-7 gap-2">
        {days.map((day) => (
          <div key={day} className={cn('space-y-2 rounded-lg border bg-card p-2', day === today && 'border-primary')}>
            <button type="button" onClick={() => onDay(day)} className="w-full text-left text-sm font-medium hover:underline">
              {day === today ? 'Today' : formatShortDay(day)}
            </button>
            {doctors.map((d) => {
              const appointments = data.appointments.filter((a) => a.doctor_id === d.id && dateOf(a.slot_start) === day)
              const slots = (data.slots.get(d.id) ?? []).filter((s) => dateOf(s.start) === day)
              if (appointments.length === 0 && slots.length === 0) return null
              const entries = [
                ...appointments.map((a) => ({ at: a.slot_start, appointment: a, slot: null })),
                ...slots.map((s) => ({ at: s.start, appointment: null, slot: s })),
              ].sort((a, b) => a.at.localeCompare(b.at))
              return (
                <div key={d.id} className="space-y-1">
                  {showDoctor && (
                    <p className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                      <span className={cn('size-2 rounded-full', colour(d.id))} />
                      {d.name}
                    </p>
                  )}
                  <div className="flex flex-wrap gap-1">
                    {entries.map((e) =>
                      e.appointment ? (
                        <span
                          key={`a${e.appointment.id}`}
                          title={`${formatTime(e.at)} ${e.appointment.patient_name} · ${e.appointment.status}`}
                          className="w-full truncate rounded bg-primary/10 px-1.5 py-0.5 text-xs"
                        >
                          {formatTime(e.at)} {e.appointment.patient_name}
                        </span>
                      ) : (
                        <button
                          key={`s${e.at}`}
                          type="button"
                          onClick={() => onSlot(d, e.slot!)}
                          aria-label={`Book ${d.name} on ${formatShortDay(e.at)} at ${formatTime(e.at)}`}
                          className="rounded border border-dashed border-primary/40 px-1 py-0.5 text-xs text-primary tabular-nums hover:bg-primary/10"
                        >
                          {formatTime(e.at)}
                        </button>
                      ),
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        ))}
      </div>
    </div>
  )
}
