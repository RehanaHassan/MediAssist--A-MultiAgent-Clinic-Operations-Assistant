/** Visit Notes as the Doctor and Patient screens use them (MA-14), and the SOAP Draft (MA-23). */

import { api } from '@/lib/api'
import type { Appointment } from '@/lib/clinic'
import type { Patient } from '@/lib/patients'

/** The full note: only Doctors ever receive it. */
export type VisitNote = {
  id: number
  appointment_id: number
  subjective: string
  objective: string
  assessment: string
  plan: string
  approved_by_id: number
  approved_by_name: string
  approved_at: string
}

/** GET /patients/{id}/history (Doctor). Entries are newest first. */
export type PatientHistory = {
  patient: Patient
  entries: { appointment: Appointment; visit_note: VisitNote | null }[]
}

/** POST /appointments/{id}/visit-note */
export type SavedVisitNote = { appointment: Appointment; visit_note: VisitNote }

/** GET /visit-notes/plans (Patient): the only part of a Visit Note a Patient sees. */
export type VisitPlan = {
  appointment_id: number
  slot_start: string
  doctor_name: string
  specialty: string
  plan: string
}

export type SoapForm = Pick<VisitNote, 'subjective' | 'objective' | 'assessment' | 'plan'>

/** POST /appointments/{id}/soap-draft: an AI draft from the Consultation Note. Nothing is
 * saved: the Doctor edits it, and "Approve and save" posts the edited text as the Visit Note. */
export const generateSoapDraft = (appointmentId: number, consultationNote: string) =>
  api.post<SoapForm>(`/appointments/${appointmentId}/soap-draft`, { consultation_note: consultationNote })

export const MAX_CONSULTATION_NOTE = 10000

export const emptySoap: SoapForm = { subjective: '', objective: '', assessment: '', plan: '' }

export const soapSections: { key: keyof SoapForm; label: string; hint: string }[] = [
  { key: 'subjective', label: 'Subjective', hint: 'What the Patient tells you: complaints and history.' },
  { key: 'objective', label: 'Objective', hint: 'What you find: examination, vitals, results.' },
  { key: 'assessment', label: 'Assessment', hint: 'Your diagnosis or impression.' },
  { key: 'plan', label: 'Plan', hint: 'What happens next. The Patient sees this part.' },
]

export const doctorPaths = {
  patientHistory: (patientId: number) => `/doctor/patients/${patientId}`,
  visitNote: (appointmentId: number) => `/doctor/visit-note/${appointmentId}`,
}
