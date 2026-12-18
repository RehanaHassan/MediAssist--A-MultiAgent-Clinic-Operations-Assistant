import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Link, useSearchParams } from 'react-router'
import { ArrowLeft, CheckCircle2, Loader2, Stethoscope } from 'lucide-react'

import { roleHome } from '@/auth/roles'
import { FormError } from '@/components/AuthLayout'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { Button } from '@/components/ui/button'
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
import { cn } from '@/lib/utils'

/** Booking-rule refusals in a Patient's words (the API's own messages are written for any Role). */
const PATIENT_MESSAGES: Record<string, string> = {
  slot_taken: 'Someone has just booked that time. Please choose another.',
  slot_in_past: 'That time has already passed. Please choose a later one.',
  slot_too_far_ahead: 'Appointments can be booked up to 14 days ahead. Please choose an earlier day.',
  outside_schedule: 'The Doctor is not seeing patients at that time. Please choose one of the times shown.',
  doctor_on_leave: 'The Doctor is on leave that day. Please choose another day.',
  doctor_inactive: 'This Doctor is no longer taking appointments. Please choose another Doctor.',
  same_doctor_same_day:
    'You already have an appointment with this Doctor that day. Reschedule that one instead, or choose another day.',
  same_slot: 'Your appointment is already at that time. Choose a different time to move it.',
  slot_started: 'This appointment has already started, so it can no longer be moved.',
  not_booked: 'This appointment was cancelled or has already taken place, so it can no longer be moved.',
  profile_incomplete: 'Please complete your profile before booking.',
}

/** Refusals that mean "this Slot is no longer free": reload the Slots and choose again. */
const STALE_SLOT = new Set(['slot_taken', 'slot_in_past', 'slot_too_far_ahead', 'outside_schedule', 'doctor_on_leave'])

/**
 * Story 18 (and 9 on screen): Doctor -> day -> free Slot -> Confirmation -> result.
 * With ?reschedule=<id> the Doctor is fixed and the chosen Slot moves that Appointment.
 */
export function BookPage() {
  const [params] = useSearchParams()
  const rescheduleId = params.get('reschedule')

  const [clinic, setClinic] = useState<Clinic | null>(null)
  const [doctors, setDoctors] = useState<Doctor[] | null>(null)
  const [moving, setMoving] = useState<Appointment | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)

  const [doctor, setDoctor] = useState<Doctor | null>(null)
  const [slots, setSlots] = useState<{ doctorId: number; version: number; list: Slot[] } | null>(null)
  const [slotsVersion, setSlotsVersion] = useState(0)
  const [day, setDay] = useState<string | null>(null)
  const [slot, setSlot] = useState<Slot | null>(null)

  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<Appointment | null>(null)

  // Clinic, Doctors and (when rescheduling) the Appointment being moved.
  useEffect(() => {
    let current = true
    Promise.all([
      api.get<Clinic>('/clinic'),
      api.get<Doctor[]>('/doctors'),
      rescheduleId ? api.get<Appointment>(`/appointments/${rescheduleId}`) : Promise.resolve(null),
    ]).then(
      ([c, ds, appointment]) => {
        if (!current) return
        setClinic(c)
        setDoctors(ds)
        if (appointment) {
          setMoving(appointment)
          setDoctor({ id: appointment.doctor_id, name: appointment.doctor_name, specialty: appointment.specialty })
        }
      },
      () => current && setLoadError('Could not load the booking screen. Refresh the page to try again.'),
    )
    return () => {
      current = false
    }
  }, [rescheduleId])

  // Free Slots for the chosen Doctor over the whole booking window.
  useEffect(() => {
    if (!doctor) return
    let current = true
    api.get<Slots>(`/slots?doctor_id=${doctor.id}`).then(
      (result) => current && setSlots({ doctorId: doctor.id, version: slotsVersion, list: result.slots }),
      () => current && setLoadError('Could not load free times. Try again.'),
    )
    return () => {
      current = false
    }
  }, [doctor, slotsVersion])

  const slotsReady = slots !== null && doctor !== null && slots.doctorId === doctor.id && slots.version === slotsVersion
  const byDay = useMemo(() => {
    const map = new Map<string, Slot[]>()
    if (slotsReady) for (const s of slots.list) map.set(dateOf(s.start), [...(map.get(dateOf(s.start)) ?? []), s])
    return map
  }, [slots, slotsReady])
  const days = clinic ? nextDays(clinic.today, clinic.booking_window_days + 1) : []

  const chooseDoctor = (d: Doctor) => {
    setDoctor(d)
    setDay(null)
    setSlot(null)
    setError(null)
  }

  const chooseDay = (d: string) => {
    setDay(d)
    setSlot(null)
    setError(null)
  }

  const confirm = async () => {
    if (!doctor || !slot) return
    setBusy(true)
    setError(null)
    try {
      const appointment = moving
        ? await api.post<Appointment>(`/appointments/${moving.id}/reschedule`, { new_slot_start: slot.start })
        : await api.post<Appointment>('/appointments', { doctor_id: doctor.id, slot_start: slot.start })
      setDone(appointment)
    } catch (err) {
      setError(PATIENT_MESSAGES[errorCode(err) ?? ''] ?? errorMessage(err) ?? 'Something went wrong. Nothing was changed; try again.')
      if (STALE_SLOT.has(errorCode(err) ?? '')) {
        setSlot(null)
        setSlotsVersion((v) => v + 1)
      }
    } finally {
      setConfirming(false)
      setBusy(false)
    }
  }

  if (done) {
    return (
      <section className="mx-auto max-w-md space-y-6">
        <div className="space-y-4 rounded-lg border bg-card p-6 text-center">
          <CheckCircle2 className="mx-auto size-10 text-primary" />
          <h1 className="text-xl font-semibold">{moving ? 'Appointment moved' : 'Appointment booked'}</h1>
          <p>
            <span className="font-medium">{done.doctor_name}</span> ({done.specialty})
            <br />
            {formatLongDate(done.slot_start)} at {formatTime(done.slot_start)}
          </p>
          <p className="text-sm text-muted-foreground">If you gave an email, a confirmation is on its way.</p>
          <div className="flex flex-col gap-2 sm:flex-row sm:justify-center">
            <Button asChild>
              <Link to={roleHome.Patient}>My appointments</Link>
            </Button>
            {!moving && (
              <Button variant="outline" onClick={() => (setDone(null), setSlot(null), setSlotsVersion((v) => v + 1))}>
                Book another
              </Button>
            )}
          </div>
        </div>
      </section>
    )
  }

  return (
    <section className="space-y-6">
      <div className="space-y-1">
        <Link to={roleHome.Patient} className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft className="size-4" /> My appointments
        </Link>
        <h1 className="text-2xl font-semibold tracking-tight">{moving ? 'Reschedule appointment' : 'Book an appointment'}</h1>
        {moving && (
          <p className="text-muted-foreground">
            Now: {moving.doctor_name}, {formatLongDate(moving.slot_start)} at {formatTime(moving.slot_start)}. Choose a new time.
          </p>
        )}
      </div>

      <FormError message={loadError} />
      {(!clinic || !doctors) && !loadError && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}

      {clinic && doctors && (
        <>
          {/* 1. Doctor */}
          <Step number={1} title="Choose a Doctor">
            {moving ? (
              <DoctorCard doctor={doctor!} selected />
            ) : doctors.length === 0 ? (
              <p className="text-sm text-muted-foreground">No Doctors are taking appointments right now.</p>
            ) : (
              <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                {doctors.map((d) => (
                  <DoctorCard key={d.id} doctor={d} selected={doctor?.id === d.id} onClick={() => chooseDoctor(d)} />
                ))}
              </div>
            )}
          </Step>

          {/* 2. Day */}
          {doctor && (
            <Step number={2} title="Choose a day">
              {!slotsReady ? (
                <p className="text-sm text-muted-foreground">
                  <Loader2 className="mr-2 inline size-4 animate-spin" /> Finding free times…
                </p>
              ) : (
                <div className="-mx-1 flex gap-2 overflow-x-auto px-1 pb-2">
                  {days.map((d) => {
                    const free = byDay.get(d)?.length ?? 0
                    return (
                      <button
                        key={d}
                        type="button"
                        disabled={free === 0}
                        aria-pressed={day === d}
                        onClick={() => chooseDay(d)}
                        className={cn(
                          'flex min-w-20 shrink-0 flex-col items-center rounded-lg border px-3 py-2 text-sm transition-colors',
                          'disabled:cursor-not-allowed disabled:opacity-40',
                          day === d ? 'border-primary bg-primary text-primary-foreground' : 'bg-card hover:border-primary/50',
                        )}
                      >
                        <span className="font-medium">{d === clinic.today ? 'Today' : formatShortDay(d).split(' ')[0]}</span>
                        <span>{formatShortDay(d).split(' ').slice(1).join(' ')}</span>
                        <span className={cn('text-xs', day === d ? 'text-primary-foreground/80' : 'text-muted-foreground')}>
                          {free ? `${free} free` : 'No times'}
                        </span>
                      </button>
                    )
                  })}
                </div>
              )}
              {slotsReady && byDay.size === 0 && (
                <p className="text-sm text-muted-foreground">No free times in the next {clinic.booking_window_days} days.</p>
              )}
            </Step>
          )}

          {/* 3. Slot */}
          {doctor && day && slotsReady && (
            <Step number={3} title={`Choose a time on ${formatLongDate(day)}`}>
              <div className="grid grid-cols-3 gap-2 sm:grid-cols-6 lg:grid-cols-8">
                {(byDay.get(day) ?? []).map((s) => (
                  <button
                    key={s.start}
                    type="button"
                    aria-pressed={slot?.start === s.start}
                    onClick={() => (setSlot(s), setError(null))}
                    className={cn(
                      'rounded-md border px-2 py-2 text-sm transition-colors',
                      slot?.start === s.start ? 'border-primary bg-primary text-primary-foreground' : 'bg-card hover:border-primary/50',
                    )}
                  >
                    {formatTime(s.start)}
                  </button>
                ))}
              </div>
            </Step>
          )}

          <FormError message={error} />

          <div className="sticky bottom-0 -mx-4 border-t bg-background/95 px-4 py-3 backdrop-blur sm:static sm:mx-0 sm:border-0 sm:bg-transparent sm:p-0">
            <Button className="w-full sm:w-auto" disabled={!slot} onClick={() => setConfirming(true)}>
              {moving ? 'Review new time' : 'Review booking'}
            </Button>
          </div>
        </>
      )}

      <ConfirmDialog
        open={confirming && slot !== null && doctor !== null}
        title={moving ? 'Move this appointment?' : 'Book this appointment?'}
        confirmLabel={moving ? 'Confirm new time' : 'Confirm booking'}
        busy={busy}
        onConfirm={() => void confirm()}
        onCancel={() => setConfirming(false)}
      >
        {doctor && slot && (
          <>
            <p>
              <span className="font-medium">{doctor.name}</span> ({doctor.specialty})
            </p>
            {moving && (
              <p className="text-muted-foreground line-through">
                {formatLongDate(moving.slot_start)} at {formatTime(moving.slot_start)}
              </p>
            )}
            <p className="font-medium">
              {formatLongDate(slot.start)} at {formatTime(slot.start)}
            </p>
          </>
        )}
      </ConfirmDialog>
    </section>
  )
}

function Step({ number, title, children }: { number: number; title: string; children: ReactNode }) {
  return (
    <div className="space-y-3">
      <h2 className="flex items-center gap-2 font-semibold">
        <span className="flex size-6 items-center justify-center rounded-full bg-primary/10 text-sm text-primary">{number}</span>
        {title}
      </h2>
      {children}
    </div>
  )
}

function DoctorCard({ doctor, selected, onClick }: { doctor: Doctor; selected?: boolean; onClick?: () => void }) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      disabled={!onClick}
      onClick={onClick}
      className={cn(
        'flex items-center gap-3 rounded-lg border bg-card p-3 text-left transition-colors disabled:cursor-default',
        selected ? 'border-primary ring-2 ring-primary/20' : 'hover:border-primary/50',
      )}
    >
      <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
        <Stethoscope className="size-4" />
      </span>
      <span>
        <span className="block font-medium">{doctor.name}</span>
        <span className="block text-sm text-muted-foreground">{doctor.specialty}</span>
      </span>
    </button>
  )
}
