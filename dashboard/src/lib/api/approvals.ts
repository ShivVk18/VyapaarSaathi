import { api, getPage } from "./client"
import type { Approval, ApprovalStatus } from "./types"

export const approvalsApi = {
  list: (page: number, pageSize: number, status?: ApprovalStatus, signal?: AbortSignal) =>
    getPage<Approval>("/approvals/", page, pageSize, { status }, signal),
  forOrder: (orderId: string) => api.get<Approval[]>("/approvals/", { order_id: orderId, limit: 20 }),
  approve: (id: string) => api.post<Approval>(`/approvals/${id}/approve`),
  reject: (id: string) => api.post<Approval>(`/approvals/${id}/reject`),
}
