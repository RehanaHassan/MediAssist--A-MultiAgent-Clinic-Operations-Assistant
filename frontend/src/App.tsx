import type { ReactNode } from 'react'
import { createBrowserRouter, RouterProvider } from 'react-router'

import { AuthProvider } from '@/auth/AuthProvider'
import { PublicOnly, RequireRole, RootRedirect } from '@/auth/guards'
import { roleHome, type Role } from '@/auth/roles'
import { Layout } from '@/components/Layout'
import { ChatPage } from '@/pages/ChatPage'
import { ForgotPasswordPage } from '@/pages/ForgotPasswordPage'
import { ActivityLogPage } from '@/pages/admin/ActivityLogPage'
import { DoctorSchedulePage } from '@/pages/admin/DoctorSchedulePage'
import { DoctorsPage } from '@/pages/admin/DoctorsPage'
import { LeavePage } from '@/pages/admin/LeavePage'
import { ReferenceDocumentsPage } from '@/pages/admin/ReferenceDocumentsPage'
import { StaffPage } from '@/pages/admin/StaffPage'
import { MyDayPage } from '@/pages/doctor/MyDayPage'
import { PatientHistoryPage } from '@/pages/doctor/PatientHistoryPage'
import { VisitNotePage } from '@/pages/doctor/VisitNotePage'
import { BookPage } from '@/pages/patient/BookPage'
import { MyAppointmentsPage } from '@/pages/patient/MyAppointmentsPage'
import { ProfilePage } from '@/pages/patient/ProfilePage'
import { VisitPlansPage } from '@/pages/patient/VisitPlansPage'
import { CalendarPage } from '@/pages/reception/CalendarPage'
import { ClinicCancelledPage } from '@/pages/reception/ClinicCancelledPage'
import { PatientsPage } from '@/pages/reception/PatientsPage'
import { TodayPage } from '@/pages/reception/TodayPage'
import { NotFoundPage } from '@/pages/NotFoundPage'
import { RoleHomePage } from '@/pages/RoleHomePage'
import { SignInPage } from '@/pages/SignInPage'
import { SignUpPage } from '@/pages/SignUpPage'

const roles: Role[] = ['Patient', 'Receptionist', 'Doctor', 'Admin']

/** A Role's home screen, where a later ticket has built one (the rest keep the placeholder). */
const homes: Partial<Record<Role, ReactNode>> = {
  Patient: <MyAppointmentsPage />,
  Receptionist: <TodayPage />,
  Doctor: <MyDayPage />,
}

/** Screens under each Role's home path (relative), added by later tickets. */
const roleScreens: Partial<Record<Role, { path: string; element: ReactNode }[]>> = {
  Patient: [
    { path: 'book', element: <BookPage /> },
    { path: 'visit-plans', element: <VisitPlansPage /> },
    { path: 'profile', element: <ProfilePage /> },
  ],
  Doctor: [
    { path: 'patients/:patientId', element: <PatientHistoryPage /> },
    { path: 'visit-note/:appointmentId', element: <VisitNotePage /> },
  ],
  Receptionist: [
    { path: 'calendar', element: <CalendarPage /> },
    { path: 'patients', element: <PatientsPage /> },
    { path: 'cancelled', element: <ClinicCancelledPage /> },
  ],
  Admin: [
    { path: 'doctors', element: <DoctorsPage /> },
    { path: 'doctors/:doctorId/schedule', element: <DoctorSchedulePage /> },
    { path: 'leave', element: <LeavePage /> },
    { path: 'staff', element: <StaffPage /> },
    { path: 'reference-documents', element: <ReferenceDocumentsPage /> },
    { path: 'activity-log', element: <ActivityLogPage /> },
  ],
}

const router = createBrowserRouter([
  { index: true, element: <RootRedirect /> },
  {
    element: <PublicOnly />,
    children: [
      { path: '/sign-in', element: <SignInPage /> },
      { path: '/sign-up', element: <SignUpPage /> },
      { path: '/forgot-password', element: <ForgotPasswordPage /> },
    ],
  },
  {
    element: <Layout />,
    children: [
      // Every screen of a Role lives under its home path, behind its guard.
      ...roles.map((role) => ({
        path: roleHome[role],
        element: <RequireRole role={role} />,
        children: [
          { index: true, element: homes[role] ?? <RoleHomePage role={role} /> },
          // The chat (MA-18) is open to every Role; what it can do depends on the Role.
          { path: 'chat', element: <ChatPage /> },
          ...(roleScreens[role] ?? []),
        ],
      })),
      { path: '*', element: <NotFoundPage /> },
    ],
  },
])

export default function App() {
  return (
    <AuthProvider>
      <RouterProvider router={router} />
    </AuthProvider>
  )
}
