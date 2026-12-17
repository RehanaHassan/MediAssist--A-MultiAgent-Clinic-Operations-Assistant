import { NavLink, Outlet } from 'react-router'
import { LogOut, Stethoscope } from 'lucide-react'

import { useAuth } from '@/auth/AuthProvider'
import { needsProfile, patientProfilePath, roleHome, type Role } from '@/auth/roles'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

/** Each Role sees only its own screens. Later tickets add entries here. */
const navItems: Record<Role, { to: string; label: string }[]> = {
  Patient: [
    { to: roleHome.Patient, label: 'My appointments' },
    { to: `${roleHome.Patient}/book`, label: 'Book' },
    { to: `${roleHome.Patient}/visit-plans`, label: 'My visit plans' },
    { to: patientProfilePath, label: 'Profile' },
  ],
  Doctor: [{ to: roleHome.Doctor, label: 'My day' }],
  Receptionist: [
    { to: roleHome.Receptionist, label: 'Today' },
    { to: `${roleHome.Receptionist}/calendar`, label: 'Calendar' },
    { to: `${roleHome.Receptionist}/patients`, label: 'Patients' },
    { to: `${roleHome.Receptionist}/cancelled`, label: 'Cancelled by Clinic' },
  ],
  Admin: [
    { to: roleHome.Admin, label: 'Home' },
    { to: `${roleHome.Admin}/doctors`, label: 'Doctors' },
    { to: `${roleHome.Admin}/leave`, label: 'Leave' },
    { to: `${roleHome.Admin}/staff`, label: 'Staff' },
    { to: `${roleHome.Admin}/reference-documents`, label: 'Documents' },
    { to: `${roleHome.Admin}/activity-log`, label: 'Activity log' },
  ],
}

export function Layout() {
  const { state, signOut } = useAuth()
  const me = state.status === 'signedIn' ? state.me : null

  return (
    <div className="flex min-h-svh flex-col">
      <header className="border-b bg-card">
        <div className="mx-auto flex h-14 max-w-6xl items-center gap-6 px-4">
          <NavLink to={me ? roleHome[me.role] : '/'} className="flex items-center gap-2 font-semibold">
            <Stethoscope className="size-5 text-primary" />
            MediAssist
          </NavLink>
          <nav className="flex flex-1 gap-4 overflow-x-auto whitespace-nowrap text-sm">
            {me &&
              !needsProfile(me) &&
              [...navItems[me.role], { to: `${roleHome[me.role]}/chat`, label: 'Assistant' }].map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end
                  className={({ isActive }) =>
                    cn('text-muted-foreground hover:text-foreground', isActive && 'text-foreground font-medium')
                  }
                >
                  {item.label}
                </NavLink>
              ))}
          </nav>
          {me && (
            <div className="flex items-center gap-3">
              <span className="hidden text-sm text-muted-foreground sm:inline">
                {me.name || me.email} · {me.role}
              </span>
              <Button variant="outline" size="sm" onClick={() => void signOut()}>
                <LogOut /> Sign out
              </Button>
            </div>
          )}
        </div>
      </header>
      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-8">
        <Outlet />
      </main>
    </div>
  )
}
