import { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'
import { CheckCircle2, History, Loader2, NotebookPen } from 'lucide-react'

import { useAuth } from '@/auth/AuthProvider'
import { FormError } from '@/components/AuthLayout'
import { PatientPicker } from '@/components/PatientPicker'
import { StatusBadge } from '@/components/StatusBadge'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import { formatLongDate, formatTime, type Appointment, type Clinic } from '@/lib/clinic'
import { doctorPaths } from '@/lib/visitNotes'

type Loaded = { clinic: Clinic; appointments: Appointment[] }

/** Story 45: the Doctor's own Appointments today; story 46: open any Patient's history. */
export function MyDayPage() {
  const { state } = useAuth()
  const doctorId = state.status === 'signedIn' ? state.me.doctor_id : null
  const notice = (useLocation().state as { notice?: string } | null)?.notice ?? null
  const navigate = useNavigate()
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)

  useEffect(() => {
    if (doctorId === null) return
    let current = true
    api
      .get<Clinic>('/clinic')
      .then((clinic) =>
        api
          .get<Appointment[]>(`/appointments?doctor_id=${doctorId}&date_from=${clinic.today}&date_to=${clinic.today}`)
          .then((appointments) => current && setLoaded({ clinic, appointments })),
      )
      .catch(() => current && setLoadError("Could not load today's appointments. Refresh the page to try again."))
    return () => {
      current = false
    }
  }, [doctorId])

  const shown = (loaded?.appointments ?? []).filter((a) => a.status !== 'Cancelled')

  return (
    <section className="space-y-8">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">My day</h1>
        <p className="text-muted-foreground">{loaded ? formatLongDate(loaded.clinic.today) : ' '}</p>
      </div>

      {notice && (
        <p role="status" className="flex items-start gap-2 rounded-md border border-primary/30 bg-primary/5 px-3 py-2 text-sm">
          <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-primary" /> {notice}
        </p>
      )}
      <FormError message={doctorId === null ? 'This account is not linked to a Doctor record.' : loadError} />

      {!loaded && !loadError && doctorId !== null && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}

      {loaded &&
        (shown.length === 0 ? (
          <p className="rounded-lg border bg-card p-6 text-center text-muted-foreground">No appointments today.</p>
        ) : (
          <ul className="divide-y rounded-lg border bg-card">
            {shown.map((a) => (
              <li key={a.id} className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center">
                <div className="w-20 shrink-0 font-medium tabular-nums">{formatTime(a.slot_start)}</div>
                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                  <span className="font-medium">{a.patient_name}</span>
                  <StatusBadge status={a.status} cancelledBy={a.cancelled_by} />
                </div>
                <div className="flex flex-wrap gap-2">
                  <Button variant="outline" size="sm" asChild>
                    <Link to={doctorPaths.patientHistory(a.patient_id)}>
                      <History /> History
                    </Link>
                  </Button>
                  {a.status === 'Booked' && (
                    <Button size="sm" asChild>
                      <Link to={doctorPaths.visitNote(a.id)}>
                        <NotebookPen /> Write Visit Note
                      </Link>
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        ))}

      <div className="max-w-xl space-y-3">
        <h2 className="text-lg font-semibold">Find a Patient</h2>
        <p className="text-sm text-muted-foreground">Open any Patient's history before a consultation.</p>
        <PatientPicker
          selected={null}
          allowWalkIn={false}
          onSelect={(patient) => patient && void navigate(doctorPaths.patientHistory(patient.id))}
        />
      </div>
    </section>
  )
}
