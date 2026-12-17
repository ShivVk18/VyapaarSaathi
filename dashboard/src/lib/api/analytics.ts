import { api } from "./client"
import type {
  CreditAnalytics,
  GroupBy,
  InventoryAnalytics,
  Insights,
  OrdersAnalytics,
  Overview,
  RetailersAnalytics,
  SalesAnalytics,
} from "./types"

export type Range = { start_date?: string; end_date?: string; group_by?: GroupBy }

export const analyticsApi = {
  overview: () => api.get<Overview>("/dashboard/overview"),
  sales: (range: Range & { basis?: "booked" | "delivered" }) => api.get<SalesAnalytics>("/dashboard/sales", range),
  orders: (range: Range & { top?: number }) => api.get<OrdersAnalytics>("/dashboard/orders", range),
  retailers: (range: Range & { top?: number; sort_by?: string; limit?: number }) =>
    api.get<RetailersAnalytics>("/dashboard/retailers", { start_date: range.start_date, end_date: range.end_date, top: range.top, sort_by: range.sort_by, limit: range.limit }),
  inventory: (range: Range & { top?: number }) =>
    api.get<InventoryAnalytics>("/dashboard/inventory", { start_date: range.start_date, end_date: range.end_date, top: range.top }),
  credit: (range: Range & { skip?: number; limit?: number; top?: number }) => api.get<CreditAnalytics>("/dashboard/credit", range),
  insights: (limit = 20) => api.get<Insights>("/dashboard/insights", { limit }),
}
