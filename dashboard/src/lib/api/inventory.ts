import { api, getAll, getPage } from "./client"
import type { Inventory, MovementType, StockMovement } from "./types"

export const inventoryApi = {
  all: (signal?: AbortSignal) => getAll<Inventory>("/inventory/", {}, signal),
  create: (body: { product_id: string; available_quantity: string }) => api.post<Inventory>("/inventory/", body),
  /** Server applies the delta and writes a stock movement. */
  adjust: (id: string, body: { quantity_delta: string; reason: string; movement_type: "STOCK_IN" | "ADJUSTMENT" }) =>
    api.post<Inventory>(`/inventory/${id}/adjust`, body),
  setThreshold: (id: string, low_stock_threshold: string | null) =>
    api.put<Inventory>(`/inventory/${id}/low-stock-threshold`, { low_stock_threshold }),
  movements: (page: number, pageSize: number, filters: { product_id?: string; movement_type?: MovementType }, signal?: AbortSignal) =>
    getPage<StockMovement>("/stock-movements/", page, pageSize, filters, signal),
}
