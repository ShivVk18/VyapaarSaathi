import type { NextRequest } from "next/server"

import { signInThrough } from "@/lib/server/sign-in"

/** Creates a distributor with its owner, and signs the owner in. */
export async function POST(request: NextRequest) {
  return signInThrough(request, "/auth/register", ["name", "business_name", "email", "phone", "password"])
}
