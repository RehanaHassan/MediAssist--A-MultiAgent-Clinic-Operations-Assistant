import { roleHome } from '@/auth/roles'

/** The Receptionist's screens, all under their home path. */
export const receptionPaths = {
  today: roleHome.Receptionist,
  calendar: `${roleHome.Receptionist}/calendar`,
  patients: `${roleHome.Receptionist}/patients`,
  cancelled: `${roleHome.Receptionist}/cancelled`,
}
