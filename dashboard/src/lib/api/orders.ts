import { api, getPage } from "./client"
import type { Approval, Order, OrderDetail, OrderStatus } from "./types"

export type OrderFilters = {
  status?: OrderStatus
  retailer_id?: string
  created_from?: string
  created_to?: string
}

export const ordersApi = {
  list: (page: number, pageSize: number, filters: OrderFilters, signal?: AbortSignal) =>
    getPage<Order>("/orders/", page, pageSize, filters, signal),
  recent: (limit: number, filters: OrderFilters = {}) => api.get<Order[]>("/orders/", { ...filters, limit }),
  get: (id: string) => api.get<OrderDetail>(`/orders/${id}`),
  create: (body: { retailer_id: string; notes?: string | null; items: { product_id: string; quantity: string }[] }) =>
    api.post<OrderDetail>("/orders/", body),
  confirm: (id: string) => api.post<OrderDetail>(`/orders/${id}/confirm`),
  cancel: (id: string, reason?: string) => api.post<Order>(`/orders/${id}/cancel`, { reason: reason || null }),
  changeStatus: (id: string, status: OrderStatus) => api.post<Order>(`/orders/${id}/status`, { status }),
  requestApproval: (order_id: string, reason: string) => api.post<Approval>("/approvals/", { order_id, reason }),
}
