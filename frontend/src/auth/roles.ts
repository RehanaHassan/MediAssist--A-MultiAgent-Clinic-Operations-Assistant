export type Role = 'Patient' | 'Receptionist' | 'Doctor' | 'Admin'

/** GET /me and POST /auth/register response. */
export type Me = {
  user_id: number
  role: Role
  name: string
  email: string | null
  patient_id: number | null
  doctor_id: number | null
  /** Patients only; null for Staff. */
  profile_complete: boolean | null
}

/** Each Role's home screen; every route of a Role lives under its home path. */
export const roleHome: Record<Role, string> = {
  Patient: '/patient',
  Receptionist: '/reception',
  Doctor: '/doctor',
  Admin: '/admin',
}

/** The Patient's profile page, which is also the "Complete your profile" step. */
export const patientProfilePath = `${roleHome.Patient}/profile`

/** A Patient who has not yet given name, phone, age and gender sees only the profile step. */
export const needsProfile = (me: Me) => me.role === 'Patient' && me.profile_complete === false
