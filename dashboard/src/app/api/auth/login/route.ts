import type { NextRequest } from "next/server"

import { signInThrough } from "@/lib/server/sign-in"

/** Exchanges credentials for tokens and stores them in httpOnly cookies. */
export async function POST(request: NextRequest) {
  return signInThrough(request, "/auth/login", ["distributor_id", "email", "password"])
}
