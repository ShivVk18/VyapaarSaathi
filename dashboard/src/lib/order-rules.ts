import type { OrderStatus } from "./api/types"

/**
 * Mirror of the backend's order state machine (backend/src/services/order_service.py,
 * ALLOWED_TRANSITIONS and MANUAL_TARGETS). It only decides which buttons to
 * show; the backend validates every transition and its answer wins.
 */
export const MANUAL_NEXT: Partial<Record<OrderStatus, OrderStatus[]>> = {
  RECEIVED: ["NEEDS_CLARIFICATION"],
  NEEDS_CLARIFICATION: ["RECEIVED"],
  CONFIRMED: ["PROCESSING", "DISPATCHED"],
  PROCESSING: ["DISPATCHED"],
  DISPATCHED: ["DELIVERED"],
}

/** Confirm goes through POST /orders/{id}/confirm (stock and credit checks). */
export const CONFIRMABLE: OrderStatus[] = ["RECEIVED"]

/** PENDING_APPROVAL must be decided through approvals, not cancelled. */
export const CANCELLABLE: OrderStatus[] = ["RECEIVED", "NEEDS_CLARIFICATION", "CONFIRMED", "PROCESSING"]

export const TERMINAL: OrderStatus[] = ["DELIVERED", "REJECTED", "CANCELLED"]

/** Statuses the UI flags as needing a person. */
export const ATTENTION: OrderStatus[] = ["RECEIVED", "NEEDS_CLARIFICATION", "PENDING_APPROVAL"]
