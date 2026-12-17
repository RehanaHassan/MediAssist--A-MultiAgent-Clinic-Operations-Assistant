import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { CheckCircle2, Loader2, Phone } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import { formatLongDate, formatTime, type Appointment, type Clinic } from '@/lib/clinic'
import { formatPhone } from '@/lib/patients'
import { receptionPaths } from '@/pages/reception/paths'

type Loaded = { cancelled: Appointment[]; upcoming: Appointment[] }

/**
 * Story 43: Appointments the Clinic cancelled (e.g. for a Doctor's Leave), newest
 * first, so the desk can call each Patient and rebook them. A Patient who already has
 * a later Booked Appointment with the same Doctor shows as Rebooked.
 */
export function ClinicCancelledPage() {
  const [data, setData] = useState<Loaded | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    api
      .get<Clinic>('/clinic')
      .then((clinic) =>
        Promise.all([
          api.get<Appointment[]>('/appointments?cancelled_by=Clinic'),
          api.get<Appointment[]>(`/appointments?status=Booked&date_from=${clinic.today}`),
        ]),
      )
      .then(
        ([cancelled, upcoming]) => current && setData({ cancelled: [...cancelled].reverse(), upcoming }),
        () => current && setError('Could not load the list. Refresh the page to try again.'),
      )
    return () => {
      current = false
    }
  }, [])

  const rebooked = (a: Appointment) =>
    data?.upcoming.find(
      (b) => b.patient_id === a.patient_id && b.doctor_id === a.doctor_id && Date.parse(b.created_at) >= Date.parse(a.updated_at),
    )

  return (
    <section className="space-y-6">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Cancelled by the Clinic</h1>
        <p className="text-muted-foreground">Call these Patients and rebook them.</p>
      </div>

      <FormError message={error} />
      {!data && !error && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}

      {data && data.cancelled.length === 0 && (
        <p className="rounded-lg border bg-card p-6 text-center text-muted-foreground">The Clinic has not cancelled any appointments.</p>
      )}
      {data && data.cancelled.length > 0 && (
        <ul className="divide-y rounded-lg border bg-card">
          {data.cancelled.map((a) => {
            const again = rebooked(a)
            return (
              <li key={a.id} className="flex flex-col gap-3 p-4 sm:flex-row sm:items-center">
                <div className="min-w-0 flex-1 space-y-0.5">
                  <p className="font-medium">{a.patient_name}</p>
                  <p className="text-sm text-muted-foreground">
                    Was: {a.doctor_name} · {formatLongDate(a.slot_start)} at {formatTime(a.slot_start)}
                  </p>
                  {a.patient_phone && (
                    <a className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground" href={`tel:${a.patient_phone}`}>
                      <Phone className="size-3" /> {formatPhone(a.patient_phone)}
                    </a>
                  )}
                </div>
                {again ? (
                  <span className="flex items-center gap-1 text-sm text-primary">
                    <CheckCircle2 className="size-4" /> Rebooked for {formatLongDate(again.slot_start)} at {formatTime(again.slot_start)}
                  </span>
                ) : (
                  <Button size="sm" asChild>
                    <Link to={`${receptionPaths.calendar}?rebook=${a.id}`}>Rebook</Link>
                  </Button>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
