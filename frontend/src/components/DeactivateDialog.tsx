import { useEffect, useState } from 'react'
import { Loader2 } from 'lucide-react'

import { ConfirmDialog } from '@/components/ConfirmDialog'
import { FormError } from '@/components/AuthLayout'
import { api, errorMessage } from '@/lib/api'
import { formatLongDate, formatTime } from '@/lib/clinic'
import type { Impact, StaffMember } from '@/lib/staff'

type Props = {
  /** Who to deactivate, or null when closed. `path` is "/staff/{user id}" or "/doctors/{doctor id}". */
  staff: { path: string; name: string; role: StaffMember['role'] } | null
  onDone: (result: { staff: StaffMember; cancelled: Impact }) => void
  onCancel: () => void
}

/**
 * Story 56: before deactivating, show which Booked Appointments it would cancel
 * (a Doctor's upcoming ones; dates and times only, no Patients). Nothing changes
 * until the Admin confirms.
 */
export function DeactivateDialog({ staff, onDone, onCancel }: Props) {
  const [impact, setImpact] = useState<{ path: string; value: Impact } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    if (!staff) return
    let current = true
    api.get<Impact>(`${staff.path}/deactivation-impact`).then(
      (value) => current && setImpact({ path: staff.path, value }),
      () => current && setError('Could not check which appointments this would cancel. Close and try again.'),
    )
    return () => {
      current = false
    }
  }, [staff])

  const ready = staff !== null && impact?.path === staff.path
  const count = ready ? impact.value.count : 0

  const confirm = async () => {
    if (!staff) return
    setBusy(true)
    setError(null)
    try {
      onDone(await api.post<{ staff: StaffMember; cancelled: Impact }>(`${staff.path}/deactivate`))
    } catch (err) {
      setError(errorMessage(err) ?? 'Could not deactivate. Nothing was changed; try again.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <ConfirmDialog
      open={staff !== null}
      title={`Deactivate ${staff?.name ?? ''}?`}
      confirmLabel={count ? `Deactivate and cancel ${count}` : 'Deactivate'}
      cancelLabel="Keep active"
      destructive
      busy={busy}
      confirmDisabled={!ready}
      wide={count > 0}
      onConfirm={() => void confirm()}
      onCancel={onCancel}
    >
      <p>They can no longer sign in or use MediAssist.</p>
      {!ready && !error && (
        <p className="text-muted-foreground">
          <Loader2 className="mr-2 inline size-4 animate-spin" /> Checking appointments…
        </p>
      )}
      {ready && staff?.role === 'Doctor' && count === 0 && <p>They have no upcoming Booked appointments.</p>}
      {ready && count > 0 && (
        <div className="space-y-2">
          <p className="font-medium text-destructive">
            This cancels {count} upcoming Booked appointment{count === 1 ? '' : 's'}:
          </p>
          <ul className="max-h-48 space-y-0.5 overflow-y-auto rounded-md border p-2 text-muted-foreground">
            {impact!.value.appointments.map((a) => (
              <li key={a.slot_start}>
                {formatLongDate(a.slot_start)} at {formatTime(a.slot_start)}
              </li>
            ))}
          </ul>
          <p className="text-muted-foreground">
            They become Cancelled by the Clinic. Patients with an email are told, and the Receptionist sees them on the
            "Cancelled by the Clinic" list to rebook.
          </p>
        </div>
      )}
      <FormError message={error} />
    </ConfirmDialog>
  )
}
