import { Suspense, useEffect, useRef } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router'
import { Loader2, LogOut, Stethoscope } from 'lucide-react'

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
  const nav = useRef<HTMLElement>(null)
  const { pathname } = useLocation()

  // On a phone the nav scrolls sideways: keep the current screen's link in view.
  useEffect(() => {
    nav.current?.querySelector('[aria-current="page"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [pathname, me])

  return (
    <div className="flex min-h-svh flex-col">
      <header className="border-b bg-card">
        {/* MA-25: on a phone the nav gets its own scrollable row under the logo and Sign out. */}
        <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-6 gap-y-1 px-4 py-2 sm:h-14 sm:flex-nowrap sm:py-0">
          <NavLink to={me ? roleHome[me.role] : '/'} className="flex items-center gap-2 font-semibold">
            <Stethoscope className="size-5 text-primary" />
            MediAssist
          </NavLink>
          <nav
            ref={nav}
            aria-label="Main"
            className="order-last -mx-4 flex w-[calc(100%+2rem)] gap-4 overflow-x-auto whitespace-nowrap px-4 py-1 text-sm sm:order-none sm:mx-0 sm:w-auto sm:flex-1 sm:px-0"
          >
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
            <div className="ml-auto flex items-center gap-3 sm:ml-0">
              <span className="hidden text-sm text-muted-foreground lg:inline">
                {me.name || me.email} · {me.role}
              </span>
              <Button variant="outline" size="sm" onClick={() => void signOut()}>
                <LogOut /> Sign out
              </Button>
            </div>
          )}
        </div>
      </header>
      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-4 sm:py-8">
        <Suspense
          fallback={
            <p className="text-sm text-muted-foreground">
              <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
            </p>
          }
        >
          <Outlet />
        </Suspense>
      </main>
    </div>
  )
}
