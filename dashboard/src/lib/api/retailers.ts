import { api, getAll } from "./client"
import type { LedgerEntry, Retailer, RetailerBalance, RetailerCreate, RetailerUpdate } from "./types"

export const retailersApi = {
  all: (includeInactive = true, signal?: AbortSignal) =>
    getAll<Retailer>("/retailers/", { include_inactive: includeInactive }, signal),
  get: (id: string) => api.get<Retailer>(`/retailers/${id}`),
  create: (body: RetailerCreate) => api.post<Retailer>("/retailers/", body),
  update: (id: string, body: RetailerUpdate) => api.patch<Retailer>(`/retailers/${id}`, body),
  /** Soft-deactivates the retailer (backend sets is_active=false). */
  deactivate: (id: string) => api.delete<void>(`/retailers/${id}`),
  balance: (id: string) => api.get<RetailerBalance>(`/credit-ledger/retailer/${id}/balance`),
  ledger: (id: string, limit = 50) => api.get<LedgerEntry[]>(`/credit-ledger/retailer/${id}`, { limit }),
}
