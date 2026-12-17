import { api, ApiError } from "./client"
import type { Distributor, UserProfile } from "./types"

export type LoginInput = { distributor_id: string; email: string; password: string }

/** Signs in through the BFF route, which stores tokens in httpOnly cookies. */
export async function login(input: LoginInput): Promise<void> {
  const res = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
    credentials: "same-origin",
  })
  if (!res.ok) {
    const payload = await res.json().catch(() => null)
    const detail = payload?.detail
    if (Array.isArray(detail)) {
      throw new ApiError(res.status, "VALIDATION_ERROR", "Check the distributor ID, email and password format.")
    }
    const message =
      res.status === 401
        ? "Incorrect distributor ID, email or password."
        : (detail?.message as string | undefined) ?? "Sign-in failed. Try again."
    throw new ApiError(res.status, detail?.code ?? `HTTP_${res.status}`, message)
  }
}

export async function logout(): Promise<void> {
  await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" })
}

export const authApi = {
  me: () => api.get<UserProfile>("/auth/me"),
  changePassword: (body: { current_password: string; new_password: string }) =>
    api.post<void>("/auth/change-password", body),
  distributor: () => api.get<Distributor>("/distributors/me"),
  updateDistributor: (body: Partial<Pick<Distributor, "name" | "business_name" | "email">>) =>
    api.patch<Distributor>("/distributors/me", body),
}
