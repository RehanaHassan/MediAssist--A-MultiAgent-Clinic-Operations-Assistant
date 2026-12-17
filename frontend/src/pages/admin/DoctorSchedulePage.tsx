import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router'
import { ChevronLeft, Loader2 } from 'lucide-react'

import { roleHome } from '@/auth/roles'
import { FormError } from '@/components/AuthLayout'
import { ScheduleEditor } from '@/components/ScheduleEditor'
import { Button } from '@/components/ui/button'
import { api, errorMessage } from '@/lib/api'
import { fromDraft, scheduleProblem, toDraft, type AdminDoctor, type DraftBlock, type ScheduleBlock } from '@/lib/staff'

/** Story 54: edit one Doctor's Weekly Schedule. Saving replaces it; free Slots
 * follow at once, and Appointments already Booked are kept. */
export function DoctorSchedulePage() {
  const doctorId = Number(useParams().doctorId)
  const [doctor, setDoctor] = useState<AdminDoctor | null>(null)
  const [blocks, setBlocks] = useState<DraftBlock[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let current = true
    Promise.all([api.get<AdminDoctor[]>('/doctors'), api.get<ScheduleBlock[]>(`/doctors/${doctorId}/schedule`)]).then(
      ([doctors, schedule]) => {
        if (!current) return
        setDoctor(doctors.find((d) => d.id === doctorId) ?? null)
        setBlocks(toDraft(schedule))
      },
      () => current && setLoadError('Could not load this Doctor’s Weekly Schedule.'),
    )
    return () => {
      current = false
    }
  }, [doctorId])

  const change = (next: DraftBlock[]) => {
    setSaved(false)
    setError(null)
    setBlocks(next)
  }

  const save = async () => {
    if (!blocks) return
    const problem = scheduleProblem(blocks)
    if (problem) return setError(problem)
    setBusy(true)
    setError(null)
    try {
      setBlocks(toDraft(await api.put<ScheduleBlock[]>(`/doctors/${doctorId}/schedule`, fromDraft(blocks))))
      setSaved(true)
    } catch (err) {
      setError(errorMessage(err) ?? 'Could not save the Weekly Schedule. Try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="max-w-3xl space-y-6">
      <Link to={`${roleHome.Admin}/doctors`} className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground">
        <ChevronLeft className="size-4" /> Doctors
      </Link>
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Weekly Schedule{doctor && `: ${doctor.name}`}</h1>
        <p className="text-muted-foreground">
          The hours Patients can book, in 15-minute Slots. Changes apply at once; appointments already booked are kept.
        </p>
      </div>
      <FormError message={loadError} />
      {!blocks && !loadError && (
        <p className="text-sm text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
        </p>
      )}
      {blocks && (
        <>
          <ScheduleEditor blocks={blocks} onChange={change} disabled={busy || doctor?.active === false} />
          <FormError message={error} />
          {saved && (
            <p role="status" className="text-sm text-primary">
              Saved. Patients see the new hours now.
            </p>
          )}
          <Button onClick={() => void save()} disabled={busy || doctor?.active === false}>
            {busy && <Loader2 className="animate-spin" />}
            Save Weekly Schedule
          </Button>
        </>
      )}
    </section>
  )
}
