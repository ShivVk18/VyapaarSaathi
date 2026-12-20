import { NextResponse, type NextRequest } from "next/server"

import {
  ACCESS_COOKIE,
  REFRESH_COOKIE,
  backendBaseUrl,
  clearSessionCookies,
  refreshTokens,
  sessionExpiredBody,
  setSessionCookies,
  type TokenResponse,
} from "@/lib/server/session"

/**
 * Authenticated pass-through to the VyapaarSaathi API.
 *
 * The browser calls /api/backend/<path>; this handler attaches the bearer
 * token from the httpOnly cookie and forwards to API_BASE_URL/<path>. All
 * authorization still happens in the backend: this layer only carries the
 * session. When the access token is missing or rejected it refreshes once
 * (de-duplicated, see refreshTokens) and retries.
 */

// Token-issuing endpoints must never answer the browser directly, or the
// tokens would be readable by page scripts. They go through /api/auth/*.
const BLOCKED = new Set(["auth/login", "auth/register", "auth/refresh", "auth/logout"])
const FORWARD_REQUEST_HEADERS = ["content-type", "accept"]
const FORWARD_RESPONSE_HEADERS = ["content-type"]

async function handle(request: NextRequest, ctx: RouteContext<"/api/backend/[...path]">) {
  const { path } = await ctx.params
  if (path.some((seg) => seg === "" || seg === "." || seg === ".." || seg.includes("/"))) {
    return NextResponse.json({ detail: { code: "NOT_FOUND", message: "Not found." } }, { status: 404 })
  }
  const joined = path.join("/")
  if (BLOCKED.has(joined)) {
    return NextResponse.json({ detail: { code: "NOT_FOUND", message: "Not found." } }, { status: 404 })
  }
  // FastAPI collection routes are declared with a trailing slash ("/orders/");
  // keep whatever the caller sent so no redirect is needed.
  const trailing = request.nextUrl.pathname.endsWith("/") ? "/" : ""
  const target = `${backendBaseUrl()}/${path.map(encodeURIComponent).join("/")}${trailing}${request.nextUrl.search}`

  const headers = new Headers()
  for (const name of FORWARD_REQUEST_HEADERS) {
    const value = request.headers.get(name)
    if (value) headers.set(name, value)
  }
  const body = ["GET", "HEAD"].includes(request.method) ? undefined : await request.arrayBuffer()

  let access = request.cookies.get(ACCESS_COOKIE)?.value
  const refresh = request.cookies.get(REFRESH_COOKIE)?.value
  const userAgent = request.headers.get("user-agent") ?? undefined
  let renewed: TokenResponse | null = null

  if (!access && refresh) {
    renewed = await refreshTokens(refresh, userAgent)
    if (!renewed) return expired()
    access = renewed.access_token
  }
  if (!access) return expired()

  const send = (token: string) => {
    const h = new Headers(headers)
    h.set("Authorization", `Bearer ${token}`)
    return fetch(target, { method: request.method, headers: h, body, cache: "no-store", redirect: "manual" })
  }

  let upstream: Response
  try {
    upstream = await send(access)
    if ((await isTokenRejection(upstream)) && refresh && !renewed) {
      renewed = await refreshTokens(refresh, userAgent)
      if (!renewed) return expired()
      upstream = await send(renewed.access_token)
    }
  } catch {
    return NextResponse.json(
      { detail: { code: "BACKEND_UNAVAILABLE", message: "The VyapaarSaathi API could not be reached." } },
      { status: 502 },
    )
  }

  // Other 401s (e.g. a wrong current password) are answers, not session expiry.
  if (await isTokenRejection(upstream)) return expired()

  const outHeaders = new Headers()
  for (const name of FORWARD_RESPONSE_HEADERS) {
    const value = upstream.headers.get(name)
    if (value) outHeaders.set(name, value)
  }
  const payload = upstream.status === 204 ? null : await upstream.arrayBuffer()
  const out = new NextResponse(payload, { status: upstream.status, headers: outHeaders })
  if (renewed) setSessionCookies(out, renewed)
  return out
}

/**
 * The backend answers 401 NOT_AUTHENTICATED when the bearer token is missing,
 * invalid, expired or revoked. Reads a clone so the body can still be forwarded.
 */
async function isTokenRejection(res: Response): Promise<boolean> {
  if (res.status !== 401) return false
  try {
    const body = await res.clone().json()
    return body?.detail?.code === "NOT_AUTHENTICATED"
  } catch {
    return true
  }
}

function expired() {
  const out = NextResponse.json(sessionExpiredBody(), { status: 401 })
  clearSessionCookies(out)
  return out
}

export { handle as GET, handle as POST, handle as PUT, handle as PATCH, handle as DELETE }
