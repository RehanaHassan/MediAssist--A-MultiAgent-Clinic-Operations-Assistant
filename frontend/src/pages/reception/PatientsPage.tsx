import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { CalendarPlus, CheckCircle2, Loader2 } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { ContactFields } from '@/components/ContactFields'
import { PatientPicker } from '@/components/PatientPicker'
import { Button } from '@/components/ui/button'
import { api, errorMessage, fieldErrors } from '@/lib/api'
import { contactBody, toContactForm, type ContactForm, type Patient } from '@/lib/patients'
import { receptionPaths } from '@/pages/reception/paths'

/** Stories 41 and 42: find any Patient, edit their contact details, or register a Walk-in. */
export function PatientsPage() {
  const [patient, setPatient] = useState<Patient | null>(null)

  return (
    <section className="mx-auto max-w-2xl space-y-6">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Patients</h1>
        <p className="text-muted-foreground">Find a Patient to update their contact details or book for them.</p>
      </div>
      <PatientPicker selected={patient} onSelect={setPatient} />
      {patient && <EditContact key={patient.id} patient={patient} onSaved={setPatient} />}
    </section>
  )
}

function EditContact({ patient, onSaved }: { patient: Patient; onSaved: (patient: Patient) => void }) {
  const [form, setForm] = useState<ContactForm>(toContactForm(patient))
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    setErrors({})
    try {
      const updated = await api.put<Patient>(`/patients/${patient.id}`, contactBody(form))
      setForm(toContactForm(updated))
      setSaved(true)
      onSaved(updated)
    } catch (err) {
      const byField = fieldErrors(err)
      if (Object.keys(byField).length) setErrors(byField)
      else setError(errorMessage(err) ?? 'Could not save. Try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-4 rounded-lg border bg-card p-4 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="font-semibold">Contact details</h2>
          <p className="text-sm text-muted-foreground">
            {patient.is_walk_in
              ? 'Walk-in Patient: no email or sign-in.'
              : patient.email
                ? `Signs in as ${patient.email}. The email comes from their sign-in and cannot be changed here.`
                : 'Uses the app.'}
          </p>
        </div>
        <Button variant="outline" size="sm" asChild>
          <Link to={`${receptionPaths.calendar}?patient=${patient.id}`}>
            <CalendarPlus /> Book for this Patient
          </Link>
        </Button>
      </div>
      <form className="space-y-4" onSubmit={submit} noValidate>
        <ContactFields idPrefix="edit" form={form} errors={errors} onChange={(f) => (setForm(f), setSaved(false))} />
        <FormError message={error} />
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={busy}>
            {busy && <Loader2 className="animate-spin" />}
            Save changes
          </Button>
          {saved && (
            <span role="status" className="flex items-center gap-1 text-sm text-primary">
              <CheckCircle2 className="size-4" /> Saved
            </span>
          )}
        </div>
      </form>
    </div>
  )
}
