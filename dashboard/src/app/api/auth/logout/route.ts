import { NextResponse, type NextRequest } from "next/server"

import { REFRESH_COOKIE, backendBaseUrl, clearSessionCookies } from "@/lib/server/session"

/** Revokes the refresh session on the backend, then clears the cookies. */
export async function POST(request: NextRequest) {
  const refreshToken = request.cookies.get(REFRESH_COOKIE)?.value
  if (refreshToken) {
    try {
      await fetch(`${backendBaseUrl()}/auth/logout`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refreshToken }),
        cache: "no-store",
      })
    } catch {
      // The cookies are cleared regardless; the backend session then expires on its own.
    }
  }
  const out = new NextResponse(null, { status: 204 })
  clearSessionCookies(out)
  return out
}
