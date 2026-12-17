import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { api } from '@/lib/api'
import { formatLongDate } from '@/lib/clinic'
import type { VisitPlan } from '@/lib/visitNotes'

/** Story 31: the date, Doctor and Plan of each past visit, newest first. */
export function VisitPlansPage() {
  const [plans, setPlans] = useState<VisitPlan[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    api.get<VisitPlan[]>('/visit-notes/plans').then(
      (list) => current && setPlans(list),
      () => current && setError('Could not load your visit plans. Refresh the page to try again.'),
    )
    return () => {
      current = false
    }
  }, [])

  return (
    <section className="mx-auto max-w-2xl space-y-6">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">My visit plans</h1>
        <p className="text-muted-foreground">What your Doctor asked you to do after each visit.</p>
      </div>

      <FormError message={error} />
      {!plans && !error && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}

      {plans &&
        (plans.length === 0 ? (
          <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
            No visit plans yet. They appear here after your Doctor completes a visit.
          </p>
        ) : (
          <ul className="space-y-3">
            {plans.map((p) => (
              <li key={p.appointment_id} className="space-y-2 rounded-lg border bg-card p-4">
                <div>
                  <p className="font-medium">{formatLongDate(p.slot_start)}</p>
                  <p className="text-sm text-muted-foreground">
                    {p.doctor_name} · {p.specialty}
                  </p>
                </div>
                <p className="whitespace-pre-wrap text-sm">{p.plan}</p>
              </li>
            ))}
          </ul>
        ))}
    </section>
  )
}
