/**
 * Firebase Authentication (ADR 0003). Firebase only proves who the user is; the
 * backend looks up their Role in its own database via GET /me.
 */
import { initializeApp } from 'firebase/app'
import { getAuth, type Auth } from 'firebase/auth'
import { FirebaseError } from 'firebase/app'

const config = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID,
  appId: import.meta.env.VITE_FIREBASE_APP_ID,
}

export const firebaseConfigured = Object.values(config).every(Boolean)

/** null when the VITE_FIREBASE_* variables are missing from .env. */
export const auth: Auth | null = firebaseConfigured ? getAuth(initializeApp(config)) : null

const messages: Record<string, string> = {
  'auth/invalid-credential': 'Wrong email or password.',
  'auth/invalid-login-credentials': 'Wrong email or password.',
  'auth/wrong-password': 'Wrong email or password.',
  'auth/user-not-found': 'Wrong email or password.',
  'auth/invalid-email': 'That email address is not valid.',
  'auth/email-already-in-use': 'An account with this email already exists. Sign in instead.',
  'auth/weak-password': 'Choose a password with at least 6 characters.',
  'auth/too-many-requests': 'Too many attempts. Wait a few minutes and try again.',
  'auth/network-request-failed': 'No internet connection. Sign-in needs internet access.',
  'auth/user-disabled': 'This account has been disabled. Contact the clinic.',
  'auth/account-exists-with-different-credential':
    'This email is already registered with a password. Sign in with email and password.',
}

/** A message fit to show the user, or null when they simply closed the Google popup. */
export function authErrorMessage(error: unknown): string | null {
  if (error instanceof FirebaseError) {
    if (error.code === 'auth/popup-closed-by-user' || error.code === 'auth/cancelled-popup-request') return null
    return messages[error.code] ?? 'Something went wrong. Please try again.'
  }
  return error instanceof Error ? error.message : String(error)
}
