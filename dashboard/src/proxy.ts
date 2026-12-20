import { NextResponse, type NextRequest } from "next/server"

/**
 * Optimistic route guard: send visitors without a session cookie to /login
 * before rendering anything. It checks presence only; the backend validates
 * every request, and an invalid session surfaces as a 401 that sends the user
 * back to /login (see lib/api/client.ts).
 */
export function proxy(request: NextRequest) {
  const hasSession = request.cookies.has("vs_refresh")
  const { pathname, search } = request.nextUrl

  if ((pathname.startsWith("/dashboard") || pathname.startsWith("/onboarding")) && !hasSession) {
    const url = new URL("/login", request.url)
    url.searchParams.set("next", pathname + search)
    return NextResponse.redirect(url)
  }
  if ((pathname === "/login" || pathname === "/signup") && hasSession && !request.nextUrl.searchParams.has("expired")) {
    return NextResponse.redirect(new URL("/dashboard", request.url))
  }
  return NextResponse.next()
}

export const config = {
  matcher: ["/dashboard/:path*", "/onboarding/:path*", "/login", "/signup"],
}
