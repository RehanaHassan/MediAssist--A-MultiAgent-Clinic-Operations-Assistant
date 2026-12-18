import { useEffect, useState, type FormEvent } from 'react'
import { Loader2, Search, UserPlus } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { ContactFields } from '@/components/ContactFields'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { api, errorMessage, fieldErrors } from '@/lib/api'
import { contactBody, emptyContact, formatPhone, type ContactForm, type Patient } from '@/lib/patients'
import { cn } from '@/lib/utils'

type Props = {
  selected: Patient | null
  onSelect: (patient: Patient | null) => void
  /** Show the "Register a Walk-in Patient" form (stories 40, 41). */
  allowWalkIn?: boolean
}

/** Find a Patient by name, mobile number or CNIC, or register a Walk-in on the spot. */
export function PatientPicker({ selected, onSelect, allowWalkIn = true }: Props) {
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<{ query: string; list: Patient[] } | null>(null)
  const [searchError, setSearchError] = useState<string | null>(null)
  const [registering, setRegistering] = useState(false)

  const term = query.trim()
  useEffect(() => {
    if (term.length < 2) return
    let current = true
    const timer = setTimeout(() => {
      api.get<Patient[]>(`/patients?search=${encodeURIComponent(term)}`).then(
        (list) => {
          if (!current) return
          setResults({ query: term, list })
          setSearchError(null)
        },
        () => current && setSearchError('Search failed. Try again.'),
      )
    }, 250)
    return () => {
      current = false
      clearTimeout(timer)
    }
  }, [term])

  const searching = term.length >= 2 && results?.query !== term && !searchError
  const list = term.length >= 2 && results?.query === term ? results.list : null

  if (selected) {
    return (
      <div className="flex items-start justify-between gap-3 rounded-lg border bg-muted/40 p-3">
        <PatientLine patient={selected} />
        <Button variant="ghost" size="sm" onClick={() => onSelect(null)}>
          Change
        </Button>
      </div>
    )
  }

  if (registering) {
    return (
      <WalkInForm
        initialName={/\d/.test(term) ? '' : term}
        initialPhone={/\d/.test(term) ? term : ''}
        onDone={(patient) => {
          setRegistering(false)
          onSelect(patient)
        }}
        onCancel={() => setRegistering(false)}
      />
    )
  }

  return (
    <div className="space-y-2">
      <div className="relative">
        <Search className="absolute top-2.5 left-2.5 size-4 text-muted-foreground" />
        <Input
          aria-label="Search Patients"
          placeholder="Name, mobile number or CNIC"
          className="pl-8"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      </div>
      <FormError message={searchError} />
      {searching && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Searching…
        </p>
      )}
      {list && list.length === 0 && <p className="text-sm text-muted-foreground">No Patient matches “{term}”.</p>}
      {list && list.length > 0 && (
        <ul className="max-h-60 divide-y overflow-y-auto rounded-lg border" aria-label="Matching Patients">
          {list.map((patient) => (
            <li key={patient.id}>
              <button
                type="button"
                onClick={() => onSelect(patient)}
                className="w-full px-3 py-2 text-left hover:bg-accent focus-visible:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
              >
                <PatientLine patient={patient} />
              </button>
            </li>
          ))}
        </ul>
      )}
      {allowWalkIn && (
        <Button variant="outline" size="sm" onClick={() => setRegistering(true)}>
          <UserPlus /> Register a Walk-in Patient
        </Button>
      )}
    </div>
  )
}

export function PatientLine({ patient, className }: { patient: Patient; className?: string }) {
  return (
    <span className={cn('block text-sm', className)}>
      <span className="font-medium">{patient.name}</span>
      {patient.is_walk_in && (
        <span className="ml-2 rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground">Walk-in</span>
      )}
      <span className="block text-muted-foreground">
        {[formatPhone(patient.phone), patient.age !== null && `${patient.age} yrs`, patient.gender, patient.cnic]
          .filter(Boolean)
          .join(' · ')}
      </span>
    </span>
  )
}

function WalkInForm({
  initialName,
  initialPhone,
  onDone,
  onCancel,
}: {
  initialName: string
  initialPhone: string
  onDone: (patient: Patient) => void
  onCancel: () => void
}) {
  const [form, setForm] = useState<ContactForm>({ ...emptyContact, name: initialName, phone: initialPhone })
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    setErrors({})
    try {
      onDone(await api.post<Patient>('/patients/walk-in', contactBody(form)))
    } catch (err) {
      const byField = fieldErrors(err)
      if (Object.keys(byField).length) setErrors(byField)
      else setError(errorMessage(err) ?? 'Could not register the Patient. Try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className="space-y-3 rounded-lg border p-3" onSubmit={submit} noValidate>
      <div>
        <h3 className="font-medium">Register a Walk-in Patient</h3>
        <p className="text-sm text-muted-foreground">No email or sign-in needed.</p>
      </div>
      <ContactFields idPrefix="walk-in" form={form} errors={errors} onChange={setForm} />
      <FormError message={error} />
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={busy}>
          {busy && <Loader2 className="animate-spin" />}
          Register
        </Button>
        <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={onCancel}>
          Back to search
        </Button>
      </div>
    </form>
  )
}
