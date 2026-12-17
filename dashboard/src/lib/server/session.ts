/**
 * Server-side session handling for the backend-for-frontend (BFF).
 *
 * The VyapaarSaathi API issues bearer tokens in JSON bodies and has no CORS
 * configuration, so the browser never talks to it directly. Route handlers in
 * this app call it server-side and keep both tokens in httpOnly cookies:
 * JavaScript in the page can never read them.
 *
 * Only imported by route handlers (never by client code).
 */
import type { NextResponse } from "next/server"

export const ACCESS_COOKIE = "vs_access"
export const REFRESH_COOKIE = "vs_refresh"

export type TokenResponse = {
  access_token: string
  token_type: string
  expires_in: number
  access_expires_at: string
  refresh_token: string
  refresh_expires_at: string
}

export function backendBaseUrl(): string {
  const url = process.env.API_BASE_URL
  if (!url) {
    throw new Error("API_BASE_URL is not set. Copy .env.example to .env.local and set it.")
  }
  return url.replace(/\/+$/, "")
}

const secure = process.env.NODE_ENV === "production"

export function setSessionCookies(res: NextResponse, tokens: TokenResponse) {
  res.cookies.set(ACCESS_COOKIE, tokens.access_token, {
    httpOnly: true,
    secure,
    sameSite: "lax",
    path: "/",
    // Expire the cookie a little before the token so we refresh proactively.
    maxAge: Math.max(tokens.expires_in - 30, 1),
  })
  res.cookies.set(REFRESH_COOKIE, tokens.refresh_token, {
    httpOnly: true,
    secure,
    sameSite: "lax",
    path: "/",
    expires: new Date(tokens.refresh_expires_at),
  })
}

export function clearSessionCookies(res: NextResponse) {
  res.cookies.set(ACCESS_COOKIE, "", { httpOnly: true, secure, sameSite: "lax", path: "/", maxAge: 0 })
  res.cookies.set(REFRESH_COOKIE, "", { httpOnly: true, secure, sameSite: "lax", path: "/", maxAge: 0 })
}

/**
 * The backend rotates refresh tokens and treats a rotated token presented
 * again as theft (it revokes the whole session family). Several requests from
 * one page can find an expired access token at the same moment, so refreshes
 * are de-duplicated per refresh token, and the outcome is remembered briefly
 * for requests that were already in flight with the old cookie.
 *
 * This map is per server process. A multi-instance deployment needs sticky
 * sessions or a shared lock for the same guarantee.
 */
type RefreshOutcome = { tokens: TokenResponse | null; at: number }
const inflight = new Map<string, Promise<TokenResponse | null>>()
const recent = new Map<string, RefreshOutcome>()
const RECENT_TTL_MS = 30_000

export async function refreshTokens(refreshToken: string, deviceInfo?: string): Promise<TokenResponse | null> {
  const now = Date.now()
  for (const [key, value] of recent) {
    if (now - value.at > RECENT_TTL_MS) recent.delete(key)
  }
  const cached = recent.get(refreshToken)
  if (cached) return cached.tokens

  let pending = inflight.get(refreshToken)
  if (!pending) {
    pending = (async () => {
      try {
        const res = await fetch(`${backendBaseUrl()}/auth/refresh`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: refreshToken, device_info: deviceInfo?.slice(0, 255) }),
          cache: "no-store",
        })
        if (!res.ok) return null
        return (await res.json()) as TokenResponse
      } catch {
        return null
      }
    })()
    inflight.set(refreshToken, pending)
    pending.then(
      (tokens) => {
        inflight.delete(refreshToken)
        recent.set(refreshToken, { tokens, at: Date.now() })
      },
      () => inflight.delete(refreshToken),
    )
  }
  return pending
}

export function sessionExpiredBody() {
  return { detail: { code: "SESSION_EXPIRED", message: "Your session has expired. Please sign in again." } }
}
