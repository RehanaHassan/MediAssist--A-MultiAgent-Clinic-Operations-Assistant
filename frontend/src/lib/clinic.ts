/**
 * Types and helpers for Doctors, Slots and Appointments.
 *
 * Slot times from the API are clinic wall-clock time with no offset
 * ("2026-12-21T09:00:00"). They are shown exactly as written, never converted to
 * the device's timezone, and compared with the Clinic's own `now` from GET /clinic.
 */

export type Clinic = {
  name: string
  phone: string
  timezone: string
  now: string
  today: string
  booking_window_days: number
}

export type Doctor = { id: number; name: string; specialty: string; active?: boolean }

export type Slot = { start: string; end: string }

export type Slots = { doctor_id: number; timezone: string; from_date: string; to_date: string; slots: Slot[] }

export type AppointmentStatus = 'Booked' | 'Cancelled' | 'Completed' | 'No-show'

export type Appointment = {
  id: number
  patient_id: number
  patient_name: string
  patient_phone: string | null
  doctor_id: number
  doctor_name: string
  specialty: string
  slot_start: string
  slot_end: string
  status: AppointmentStatus
  cancelled_by: 'Patient' | 'Clinic' | null
  created_at: string
  updated_at: string
}

/** A wall-clock ISO string as a local Date with the same fields (for formatting only). */
function wall(iso: string): Date {
  const [day, time = '00:00:00'] = iso.split('T')
  const [y, m, d] = day.split('-').map(Number)
  const [h, min] = time.split(':').map(Number)
  return new Date(y, m - 1, d, h, min)
}

const fmt = (options: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat('en-GB', options)
const longDate = fmt({ weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' })
const shortDay = fmt({ weekday: 'short', day: 'numeric', month: 'short' })
const time = new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit' })

/** "Monday 21 December 2026" */
export const formatLongDate = (iso: string) => longDate.format(wall(iso))
/** "Mon 21 Dec" */
export const formatShortDay = (iso: string) => shortDay.format(wall(iso))
/** "9:00 AM" */
export const formatTime = (iso: string) => time.format(wall(iso))

/** The date part, "2026-12-21". */
export const dateOf = (iso: string) => iso.slice(0, 10)

/** `count` consecutive dates from `start` ("2026-12-17"), inclusive. */
export function nextDays(start: string, count: number): string[] {
  const [y, m, d] = start.split('-').map(Number)
  return Array.from({ length: count }, (_, i) => {
    const day = new Date(Date.UTC(y, m - 1, d + i))
    return day.toISOString().slice(0, 10)
  })
}

/** Wall-clock ISO strings of the same format compare correctly as strings. */
export const isBefore = (a: string, b: string) => a < b

/** A Booked Appointment can be changed until its Slot starts. */
export const canChange = (appointment: Appointment, clinicNow: string) =>
  appointment.status === 'Booked' && isBefore(clinicNow, appointment.slot_start)
