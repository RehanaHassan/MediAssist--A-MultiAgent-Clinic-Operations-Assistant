/** Clinic set-up as the Admin's screens use it (GET /doctors, /doctors/{id}/schedule, /staff). */

import { roleHome, type Role } from '@/auth/roles'
import type { Doctor } from '@/lib/clinic'

/** One block of a Weekly Schedule. weekday: 0 = Monday ... 6 = Sunday; times "09:00:00". */
export type ScheduleBlock = { weekday: number; start: string; end: string }

/** GET /doctors as the Admin sees it: deactivated Doctors too, with their Weekly Schedule. */
export type AdminDoctor = Doctor & { active: boolean; schedule: ScheduleBlock[]; email?: string | null }

export const doctorSchedulePath = (id: number) => `${roleHome.Admin}/doctors/${id}/schedule`

export type StaffMember = {
  id: number
  role: Role
  name: string
  email: string | null
  active: boolean
  doctor_id: number | null
  specialty: string | null
}

/** What deactivating would cancel: dates and times only, never Patients. */
export type Impact = { count: number; appointments: { doctor_name: string; slot_start: string }[] }

export const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']

const timeFormat = new Intl.DateTimeFormat('en-US', { hour: 'numeric', minute: '2-digit' })

/** "09:00:00" -> "9:00 AM" */
export function formatClock(value: string): string {
  const [h, m] = value.split(':').map(Number)
  return timeFormat.format(new Date(2000, 0, 1, h, m))
}

/** "Mon 9:00 AM–1:00 PM · Wed 4:00 PM–7:00 PM", or "No hours set". */
export function scheduleSummary(schedule: ScheduleBlock[]): string {
  if (schedule.length === 0) return 'No hours set'
  return schedule.map((b) => `${WEEKDAYS[b.weekday].slice(0, 3)} ${formatClock(b.start)}–${formatClock(b.end)}`).join(' · ')
}

// --- Weekly Schedule editing ---------------------------------------------------

/** A block as typed: times "HH:MM" from <input type="time">. */
export type DraftBlock = { key: number; weekday: number; start: string; end: string }

let nextKey = 1
export const newBlockKey = () => nextKey++

export function toDraft(schedule: ScheduleBlock[]): DraftBlock[] {
  return schedule.map((b) => ({ key: nextKey++, weekday: b.weekday, start: b.start.slice(0, 5), end: b.end.slice(0, 5) }))
}

export function fromDraft(blocks: DraftBlock[]): ScheduleBlock[] {
  return blocks.map(({ weekday, start, end }) => ({ weekday, start, end }))
}

/** The first problem in the blocks, in the same words the server uses, or null. */
export function scheduleProblem(blocks: DraftBlock[]): string | null {
  for (const b of blocks) {
    const day = WEEKDAYS[b.weekday]
    if (!b.start || !b.end) return `${day}: enter a start and an end time.`
    for (const t of [b.start, b.end]) {
      if (Number(t.slice(3, 5)) % 15) return `${day}: ${t} is not on the 15-minute grid (use :00, :15, :30 or :45).`
    }
    if (b.start >= b.end) return `${day}: each block must start before it ends.`
  }
  const ordered = [...blocks].sort((a, b) => a.weekday - b.weekday || a.start.localeCompare(b.start))
  for (let i = 1; i < ordered.length; i++) {
    const [a, b] = [ordered[i - 1], ordered[i]]
    if (a.weekday === b.weekday && b.start < a.end) return `${WEEKDAYS[b.weekday]}: ${a.start}–${a.end} and ${b.start}–${b.end} overlap.`
  }
  return null
}
