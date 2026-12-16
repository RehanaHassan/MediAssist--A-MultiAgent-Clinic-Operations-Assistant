import { useAuth } from '@/auth/AuthProvider'
import type { Role } from '@/auth/roles'

const content: Record<Role, { title: string; description: string }> = {
  Patient: {
    title: 'Your appointments',
    description: 'Book, reschedule and cancel appointments, and ask about the clinic and your medicines.',
  },
  Doctor: {
    title: "Today's patients",
    description: 'Your schedule, patient history and SOAP drafts to approve.',
  },
  Receptionist: {
    title: "Today's appointments",
    description: 'Manage the day at the desk: bookings, walk-ins, no-shows and the clinic calendar.',
  },
  Admin: {
    title: 'Clinic administration',
    description: 'Staff accounts, doctor schedules, leave, reference documents and the activity log.',
  },
}

/** Placeholder home screen for each Role; later tickets fill these in. */
export function RoleHomePage({ role }: { role: Role }) {
  const { state } = useAuth()
  const me = state.status === 'signedIn' ? state.me : null
  const { title, description } = content[role]

  return (
    <section className="space-y-6">
      <div className="space-y-2">
        <p className="text-sm text-muted-foreground">
          Signed in as {me?.name || me?.email || 'you'} · {role}
        </p>
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        <p className="text-muted-foreground">{description}</p>
      </div>
      {role === 'Patient' && me?.profile_complete === false && (
        <div className="rounded-lg border border-primary/30 bg-primary/5 p-4 text-sm">
          Your profile is not complete yet. You'll be asked for your name, phone, age and gender before booking.
        </div>
      )}
    </section>
  )
}
