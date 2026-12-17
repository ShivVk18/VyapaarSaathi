import { NextResponse, type NextRequest } from "next/server"

import { backendBaseUrl, setSessionCookies, type TokenResponse } from "@/lib/server/session"

/** Exchanges credentials for tokens and stores them in httpOnly cookies. */
export async function POST(request: NextRequest) {
  let body: { distributor_id?: unknown; email?: unknown; password?: unknown }
  try {
    body = await request.json()
  } catch {
    return NextResponse.json({ detail: { code: "INVALID_INPUT", message: "Invalid request body." } }, { status: 400 })
  }

  let res: Response
  try {
    res = await fetch(`${backendBaseUrl()}/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        distributor_id: body.distributor_id,
        email: body.email,
        password: body.password,
        device_info: request.headers.get("user-agent")?.slice(0, 255) ?? undefined,
      }),
      cache: "no-store",
    })
  } catch {
    return NextResponse.json(
      { detail: { code: "BACKEND_UNAVAILABLE", message: "The VyapaarSaathi API could not be reached." } },
      { status: 502 },
    )
  }

  if (!res.ok) {
    const payload = await res.json().catch(() => ({ detail: { message: "Sign-in failed." } }))
    return NextResponse.json(payload, { status: res.status })
  }

  const tokens = (await res.json()) as TokenResponse
  const out = NextResponse.json({ ok: true })
  setSessionCookies(out, tokens)
  return out
}
