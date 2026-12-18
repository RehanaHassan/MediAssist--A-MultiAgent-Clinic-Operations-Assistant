import { lazy, type ReactNode } from 'react'
import { createBrowserRouter, RouterProvider } from 'react-router'

import { AuthProvider } from '@/auth/AuthProvider'
import { PublicOnly, RequireRole, RootRedirect } from '@/auth/guards'
import { roleHome, type Role } from '@/auth/roles'
import { Layout } from '@/components/Layout'
import { ForgotPasswordPage } from '@/pages/ForgotPasswordPage'
import { NotFoundPage } from '@/pages/NotFoundPage'
import { RoleHomePage } from '@/pages/RoleHomePage'
import { SignInPage } from '@/pages/SignInPage'
import { SignUpPage } from '@/pages/SignUpPage'

// MA-25: each screen is its own chunk, loaded when first opened, so the first page load
// doesn't download the chat (assistant-ui) or other Roles' screens. Layout shows a
// loading line meanwhile (Suspense).
const ChatPage = lazy(() => import('@/pages/ChatPage').then((m) => ({ default: m.ChatPage })))
const ActivityLogPage = lazy(() => import('@/pages/admin/ActivityLogPage').then((m) => ({ default: m.ActivityLogPage })))
const DoctorSchedulePage = lazy(() => import('@/pages/admin/DoctorSchedulePage').then((m) => ({ default: m.DoctorSchedulePage })))
const DoctorsPage = lazy(() => import('@/pages/admin/DoctorsPage').then((m) => ({ default: m.DoctorsPage })))
const LeavePage = lazy(() => import('@/pages/admin/LeavePage').then((m) => ({ default: m.LeavePage })))
const ReferenceDocumentsPage = lazy(() => import('@/pages/admin/ReferenceDocumentsPage').then((m) => ({ default: m.ReferenceDocumentsPage })))
const StaffPage = lazy(() => import('@/pages/admin/StaffPage').then((m) => ({ default: m.StaffPage })))
const MyDayPage = lazy(() => import('@/pages/doctor/MyDayPage').then((m) => ({ default: m.MyDayPage })))
const PatientHistoryPage = lazy(() => import('@/pages/doctor/PatientHistoryPage').then((m) => ({ default: m.PatientHistoryPage })))
const VisitNotePage = lazy(() => import('@/pages/doctor/VisitNotePage').then((m) => ({ default: m.VisitNotePage })))
const BookPage = lazy(() => import('@/pages/patient/BookPage').then((m) => ({ default: m.BookPage })))
const MyAppointmentsPage = lazy(() => import('@/pages/patient/MyAppointmentsPage').then((m) => ({ default: m.MyAppointmentsPage })))
const ProfilePage = lazy(() => import('@/pages/patient/ProfilePage').then((m) => ({ default: m.ProfilePage })))
const VisitPlansPage = lazy(() => import('@/pages/patient/VisitPlansPage').then((m) => ({ default: m.VisitPlansPage })))
const CalendarPage = lazy(() => import('@/pages/reception/CalendarPage').then((m) => ({ default: m.CalendarPage })))
const ClinicCancelledPage = lazy(() => import('@/pages/reception/ClinicCancelledPage').then((m) => ({ default: m.ClinicCancelledPage })))
const PatientsPage = lazy(() => import('@/pages/reception/PatientsPage').then((m) => ({ default: m.PatientsPage })))
const TodayPage = lazy(() => import('@/pages/reception/TodayPage').then((m) => ({ default: m.TodayPage })))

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
