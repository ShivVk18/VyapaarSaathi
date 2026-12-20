import { NextResponse, type NextRequest } from "next/server"

import { backendBaseUrl, setSessionCookies, type TokenResponse } from "./session"

/**
 * Calls a token-issuing endpoint with the named body fields, keeps the tokens
 * in httpOnly cookies and answers the browser without them.
 */
export async function signInThrough(request: NextRequest, path: "/auth/login" | "/auth/register", fields: string[]) {
  let body: Record<string, unknown>
  try {
    body = await request.json()
  } catch {
    return NextResponse.json({ detail: { code: "INVALID_INPUT", message: "Invalid request body." } }, { status: 400 })
  }
  const device_info = request.headers.get("user-agent")?.slice(0, 255) ?? undefined

  let res: Response
  try {
    res = await fetch(`${backendBaseUrl()}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...Object.fromEntries(fields.map((f) => [f, body?.[f]])), device_info }),
      cache: "no-store",
    })
  } catch {
    return NextResponse.json(
      { detail: { code: "BACKEND_UNAVAILABLE", message: "The VyapaarSaathi API could not be reached." } },
      { status: 502 },
    )
  }

  if (!res.ok) {
    const payload = await res.json().catch(() => null)
    // Validation errors repeat what was sent (including the password): pass on only the field and message.
    const detail = Array.isArray(payload?.detail)
      ? payload.detail.map((d: { loc?: unknown; msg?: unknown }) => ({ loc: d.loc, msg: d.msg }))
      : (payload?.detail ?? { message: "The request failed. Try again." })
    return NextResponse.json({ detail }, { status: res.status })
  }

  const out = NextResponse.json({ ok: true })
  setSessionCookies(out, (await res.json()) as TokenResponse)
  return out
}
