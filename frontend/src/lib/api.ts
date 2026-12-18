/**
 * Thin wrapper around fetch for the MediAssist backend.
 *
 * Every request attaches the signed-in user's Firebase ID token as a Bearer token.
 * MA-25 robustness:
 * - A 401 is retried once with a freshly refreshed token (an ID token lasts an hour;
 *   a laptop waking from sleep can send an expired one). A second 401 means the
 *   session is gone: the auth layer is told, and signs the user out with a notice.
 * - A request that never reaches the backend (offline, backend down) throws a
 *   NetworkError with a plain-English message instead of the browser's "Failed to fetch".
 */

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? 'http://localhost:8000').replace(/\/$/, '')

/** `forceRefresh` asks Firebase for a new token even if the cached one looks valid. */
type TokenProvider = (forceRefresh?: boolean) => Promise<string | null>

let getIdToken: TokenProvider = async () => null
let onSessionExpired: () => void = () => undefined

/** Called by the auth layer with e.g. `(force) => user.getIdToken(force)`. */
export function setTokenProvider(provider: TokenProvider) {
  getIdToken = provider
}

/** Called by the auth layer: what to do when a refreshed token is still refused. */
export function setSessionExpiredHandler(handler: () => void) {
  onSessionExpired = handler
}

export const NETWORK_MESSAGE = "Can't reach MediAssist. Check your internet connection and try again."

/** The request never got an answer: offline, or the backend is not running. */
export class NetworkError extends Error {
  constructor() {
    super(NETWORK_MESSAGE)
    this.name = 'NetworkError'
  }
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

const isAbort = (error: unknown) => error instanceof DOMException && error.name === 'AbortError'

async function tokenFor(forceRefresh: boolean): Promise<string | null> {
  try {
    return await getIdToken(forceRefresh)
  } catch (error) {
    // Refreshing a token needs Firebase, so it fails offline too.
    if ((error as { code?: unknown }).code === 'auth/network-request-failed') throw new NetworkError()
    throw error
  }
}

async function send(path: string, init: RequestInit, forceRefresh: boolean) {
  const headers = new Headers(init.headers)
  if (!headers.has('Accept')) headers.set('Accept', 'application/json')
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const token = await tokenFor(forceRefresh)
  if (token) headers.set('Authorization', `Bearer ${token}`)

  try {
    return { response: await fetch(`${API_BASE_URL}${path}`, { ...init, headers }), token }
  } catch (error) {
    if (isAbort(error) || init.signal?.aborted) throw error
    throw new NetworkError()
  }
}

/** A signed-in request; the caller reads the response (see `apiFetch`, and the chat stream). */
export async function apiRequest(path: string, init: RequestInit = {}): Promise<Response> {
  const first = await send(path, init, false)
  if (first.response.status !== 401 || !first.token) return first.response

  // Expired token: refresh it and try once more.
  const second = await send(path, init, true)
  if (second.response.status === 401) onSessionExpired()
  return second.response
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

/** The plain-English `message` the Appointment service sends with a refusal, if any;
 * for a request that never reached the backend, the network message. */
export function errorMessage(error: unknown): string | undefined {
  if (error instanceof NetworkError) return error.message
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
