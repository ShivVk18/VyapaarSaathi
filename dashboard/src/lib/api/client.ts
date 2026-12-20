/**
 * Centralised API client for browser code.
 *
 * Every call goes to this app's /api/backend proxy, which attaches the
 * session from httpOnly cookies and forwards to the VyapaarSaathi API. Errors
 * are normalised to ApiError using the backend's {"detail": {"code",
 * "message"}} envelope (or FastAPI's validation list for 422s).
 */

const BASE = "/api/backend"

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: Record<string, unknown>
  readonly fieldErrors: { field: string; message: string }[]

  constructor(status: number, code: string, message: string, details: Record<string, unknown> = {}, fieldErrors: { field: string; message: string }[] = []) {
    super(message)
    this.name = "ApiError"
    this.status = status
    this.code = code
    this.details = details
    this.fieldErrors = fieldErrors
  }
}

type Query = Record<string, string | number | boolean | null | undefined>

export type RequestOptions = {
  query?: Query
  body?: unknown
  signal?: AbortSignal
}

function buildUrl(path: string, query?: Query): string {
  const url = `${BASE}${path.startsWith("/") ? path : `/${path}`}`
  if (!query) return url
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === "") continue
    params.set(key, String(value))
  }
  const qs = params.toString()
  return qs ? `${url}?${qs}` : url
}

export async function toApiError(res: Response): Promise<ApiError> {
  let payload: unknown = null
  try {
    payload = await res.json()
  } catch {
    // Non-JSON error body.
  }
  const detail = (payload as { detail?: unknown } | null)?.detail

  if (Array.isArray(detail)) {
    // FastAPI request validation errors.
    const fieldErrors = detail.map((d: { loc?: unknown[]; msg?: string }) => ({
      field: (d.loc ?? []).filter((x) => x !== "body" && x !== "query").join("."),
      message: d.msg ?? "Invalid value",
    }))
    const summary = fieldErrors.map((f) => (f.field ? `${f.field}: ${f.message}` : f.message)).join("; ")
    return new ApiError(res.status, "VALIDATION_ERROR", summary || "Some fields are invalid.", {}, fieldErrors)
  }
  if (detail && typeof detail === "object") {
    const { code, message, ...rest } = detail as { code?: string; message?: string }
    return new ApiError(res.status, code ?? `HTTP_${res.status}`, message ?? defaultMessage(res.status), rest)
  }
  if (typeof detail === "string") {
    return new ApiError(res.status, `HTTP_${res.status}`, detail)
  }
  return new ApiError(res.status, `HTTP_${res.status}`, defaultMessage(res.status))
}

function defaultMessage(status: number): string {
  if (status === 401) return "Your session has expired. Please sign in again."
  if (status === 403) return "You do not have permission to do this."
  if (status === 404) return "Not found."
  if (status === 409) return "This conflicts with the current state. Refresh and try again."
  if (status >= 500) return "The server ran into a problem. Try again shortly."
  return "Request failed."
}

let redirecting = false

/** A 401 after the proxy's refresh attempt means the session is gone. */
function handleUnauthenticated() {
  if (typeof window === "undefined" || redirecting) return
  redirecting = true
  const next = window.location.pathname + window.location.search
  // A full page load (not client routing) so no cached data survives the lost session.
  window.location.assign(new URL(`/login?expired=1&next=${encodeURIComponent(next)}`, window.location.origin).href)
}

export async function request<T>(method: string, path: string, opts: RequestOptions = {}): Promise<T> {
  let res: Response
  try {
    res = await fetch(buildUrl(path, opts.query), {
      method,
      headers: opts.body !== undefined ? { "Content-Type": "application/json", Accept: "application/json" } : { Accept: "application/json" },
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      credentials: "same-origin",
      signal: opts.signal,
      cache: "no-store",
    })
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err
    throw new ApiError(0, "NETWORK_ERROR", "Could not reach the server. Check your connection.")
  }

  if (res.status === 401) {
    const err = await toApiError(res)
    // Only a lost session redirects; e.g. a wrong current password is a normal error.
    if (err.code === "SESSION_EXPIRED" || err.code === "NOT_AUTHENTICATED") handleUnauthenticated()
    throw err
  }
  if (!res.ok) throw await toApiError(res)
  if (res.status === 204) return undefined as T
  const text = await res.text()
  return (text ? JSON.parse(text) : undefined) as T
}

export const api = {
  get: <T>(path: string, query?: Query, signal?: AbortSignal) => request<T>("GET", path, { query, signal }),
  post: <T>(path: string, body?: unknown, query?: Query) => request<T>("POST", path, { body: body ?? {}, query }),
  put: <T>(path: string, body?: unknown) => request<T>("PUT", path, { body: body ?? {} }),
  patch: <T>(path: string, body?: unknown) => request<T>("PATCH", path, { body: body ?? {} }),
  delete: <T>(path: string) => request<T>("DELETE", path),
}

/** Retry policy for queries (GETs only; mutations never retry). */
export function shouldRetry(failureCount: number, error: unknown): boolean {
  if (error instanceof ApiError) {
    if (error.status === 0 || error.status >= 500) return failureCount < 2
    return false
  }
  return failureCount < 1
}

export function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error) return error.message
  return "Something went wrong."
}

/**
 * Collections have no totals, so pages request one extra row to learn
 * whether a next page exists.
 */
export type Page<T> = { rows: T[]; hasMore: boolean }

export async function getPage<T>(path: string, page: number, pageSize: number, query: Query = {}, signal?: AbortSignal): Promise<Page<T>> {
  const rows = await api.get<T[]>(path, { ...query, skip: page * pageSize, limit: pageSize + 1 }, signal)
  return { rows: rows.slice(0, pageSize), hasMore: rows.length > pageSize }
}

/**
 * Loads a whole (small) collection by walking pages of the backend's maximum
 * size. Used where the UI needs the full list, e.g. to search retailers by
 * name since the API has no text search. Capped to protect the browser.
 */
export async function getAll<T>(path: string, query: Query = {}, signal?: AbortSignal, maxPageSize = 100, cap = 5000): Promise<{ rows: T[]; truncated: boolean }> {
  const rows: T[] = []
  for (let skip = 0; skip < cap; skip += maxPageSize) {
    const batch = await api.get<T[]>(path, { ...query, skip, limit: maxPageSize }, signal)
    rows.push(...batch)
    if (batch.length < maxPageSize) return { rows, truncated: false }
  }
  return { rows, truncated: true }
}
