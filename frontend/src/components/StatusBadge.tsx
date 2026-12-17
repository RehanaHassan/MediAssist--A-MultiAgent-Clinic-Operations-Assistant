import type { AppointmentStatus } from '@/lib/clinic'
import { cn } from '@/lib/utils'

const styles: Record<AppointmentStatus, string> = {
  Booked: 'bg-primary/10 text-primary',
  Completed: 'bg-emerald-100 text-emerald-800',
  Cancelled: 'bg-muted text-muted-foreground',
  'No-show': 'bg-amber-100 text-amber-800',
}

export function StatusBadge({ status, cancelledBy }: { status: AppointmentStatus; cancelledBy?: 'Patient' | 'Clinic' | null }) {
  const label = status === 'Cancelled' && cancelledBy === 'Clinic' ? 'Cancelled by Clinic' : status
  return <span className={cn('inline-block rounded-full px-2 py-0.5 text-xs font-medium', styles[status])}>{label}</span>
}
