import { api, ApiError, toApiError } from "./client"
import type { Distributor, DistributorUpdate, UserProfile } from "./types"

export type LoginInput = { email: string; password: string; distributor_id?: string }
export type RegisterInput = { name: string; business_name: string; email: string; phone: string; password: string }

/** Posts to a BFF route that stores the tokens in httpOnly cookies. */
async function startSession(path: string, input: object): Promise<void> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
    credentials: "same-origin",
  }).catch(() => {
    throw new ApiError(0, "NETWORK_ERROR", "Could not reach the server. Check your connection.")
  })
  if (!res.ok) throw await toApiError(res)
}

export async function login(input: LoginInput): Promise<void> {
  try {
    await startSession("/api/auth/login", input)
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) throw new ApiError(401, err.code, "Incorrect email or password.")
    throw err
  }
}

export const register = (input: RegisterInput) => startSession("/api/auth/register", input)

export async function logout(): Promise<void> {
  await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" })
}

export const authApi = {
  me: () => api.get<UserProfile>("/auth/me"),
  changePassword: (body: { current_password: string; new_password: string }) =>
    api.post<void>("/auth/change-password", body),
  distributor: () => api.get<Distributor>("/distributors/me"),
  updateDistributor: (body: DistributorUpdate) =>
    api.patch<Distributor>("/distributors/me", body),
}
