/**
 * Thin wrapper around fetch for the MediAssist backend.
 *
 * Every request attaches the signed-in user's Firebase ID token as a Bearer
 * token. Until MA-03 wires Firebase in, the token provider returns null and
 * requests go out unauthenticated.
 */

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000').replace(/\/$/, '')

type TokenProvider = () => Promise<string | null>

let getIdToken: TokenProvider = async () => null

/** Called by the auth layer (MA-03) with e.g. `() => auth.currentUser?.getIdToken() ?? null`. */
export function setTokenProvider(provider: TokenProvider) {
  getIdToken = provider
}

export class ApiError extends Error {
  readonly status: number
  readonly body: unknown

  constructor(status: number, body: unknown) {
    super(`API request failed with status ${status}`)
    this.status = status
    this.body = body
  }
}

/** A signed-in request; the caller reads the response (see `apiFetch`, and the chat stream). */
export async function apiRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const token = await getIdToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)

  return fetch(`${API_BASE_URL}${path}`, { ...init, headers })
}

/** A response body: parsed JSON, or text. */
export async function readBody(response: Response): Promise<unknown> {
  const isJson = response.headers.get('content-type')?.includes('application/json')
  return isJson ? response.json() : response.text()
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await apiRequest(path, init)
  const body = await readBody(response)

  if (!response.ok) throw new ApiError(response.status, body)
  return body as T
}

export const api = {
  get: <T>(path: string) => apiFetch<T>(path),
  post: <T>(path: string, data?: unknown) =>
    apiFetch<T>(path, { method: 'POST', body: data === undefined ? undefined : JSON.stringify(data) }),
  put: <T>(path: string, data?: unknown) =>
    apiFetch<T>(path, { method: 'PUT', body: data === undefined ? undefined : JSON.stringify(data) }),
  delete: <T>(path: string) => apiFetch<T>(path, { method: 'DELETE' }),
}

export type Health = { status: string; version: string; database: string }

/** The `detail` code of an error response, e.g. "slot_taken" or "forbidden_role". */
export function errorCode(error: unknown): string | undefined {
  if (!(error instanceof ApiError) || typeof error.body !== 'object' || error.body === null) return undefined
  const detail = (error.body as { detail?: unknown }).detail
  return typeof detail === 'string' ? detail : undefined
}

/** The plain-English `message` the Appointment service sends with a refusal, if any. */
export function errorMessage(error: unknown): string | undefined {
  if (!(error instanceof ApiError) || typeof error.body !== 'object' || error.body === null) return undefined
  const message = (error.body as { message?: unknown }).message
  return typeof message === 'string' ? message : undefined
}

/** FastAPI 422 validation errors as { field: message }. */
export function fieldErrors(error: unknown): Record<string, string> {
  if (!(error instanceof ApiError) || error.status !== 422 || typeof error.body !== 'object' || error.body === null) return {}
  const detail = (error.body as { detail?: unknown }).detail
  if (!Array.isArray(detail)) return {}
  const errors: Record<string, string> = {}
  for (const item of detail as { loc?: unknown[]; msg?: string }[]) {
    const field = item.loc?.[item.loc.length - 1]
    if (typeof field === 'string' && item.msg && !errors[field]) errors[field] = item.msg.replace(/^Value error, /, '')
  }
  return errors
}
