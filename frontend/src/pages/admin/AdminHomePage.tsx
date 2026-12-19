import { Link } from 'react-router'
import { CalendarOff, FileText, History, MessageSquare, Stethoscope, Users } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'

import { useAuth } from '@/auth/AuthProvider'
import { roleHome } from '@/auth/roles'

const sections: { to: string; label: string; description: string; icon: LucideIcon }[] = [
  { to: 'doctors', label: 'Doctors', description: 'Add, edit or deactivate Doctors and set their Weekly Schedules.', icon: Stethoscope },
  { to: 'leave', label: 'Leave', description: "Doctors' Leave and clinic holidays, with the appointments they cancel.", icon: CalendarOff },
  { to: 'staff', label: 'Staff', description: 'Sign-in accounts for Receptionists and Doctors.', icon: Users },
  { to: 'reference-documents', label: 'Documents', description: 'The Reference Documents the Assistant answers from and cites.', icon: FileText },
  { to: 'activity-log', label: 'Activity log', description: 'Who did what, and when, including every Assistant tool call.', icon: History },
  { to: 'chat', label: 'Assistant', description: 'Ask about the clinic, its policies and the Reference Documents.', icon: MessageSquare },
]

/** The Admin's home: a way into each admin screen. The Admin has no access to
 * Appointments, Patients or Visit Notes. */
export function AdminHomePage() {
  const { state } = useAuth()
  const me = state.status === 'signedIn' ? state.me : null

  return (
    <section className="space-y-6">
      <div className="space-y-2">
        <p className="text-sm text-muted-foreground">Signed in as {me?.name || me?.email || 'you'} · Admin</p>
        <h1 className="text-2xl font-semibold tracking-tight">Clinic administration</h1>
      </div>
      <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {sections.map(({ to, label, description, icon: Icon }) => (
          <li key={to}>
            <Link
              to={`${roleHome.Admin}/${to}`}
              className="flex h-full gap-3 rounded-lg border bg-card p-4 transition-colors hover:border-primary/60 hover:bg-primary/5"
            >
              <Icon className="mt-0.5 size-5 shrink-0 text-primary" />
              <span className="space-y-1">
                <span className="block font-medium">{label}</span>
                <span className="block text-sm text-muted-foreground">{description}</span>
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  )
}
