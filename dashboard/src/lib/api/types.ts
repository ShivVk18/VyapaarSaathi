/**
 * Types mirroring the VyapaarSaathi API's OpenAPI schemas (backend/src/schemas).
 * Money and quantities arrive as decimal strings and are kept as strings: the
 * frontend formats them but never does arithmetic on balances or totals.
 */

export type UUID = string
export type Decimal = string
export type ISODateTime = string

export type UserRole = "OWNER" | "STAFF"

export type UserProfile = {
  id: UUID
  distributor_id: UUID
  name: string
  email: string
  role: UserRole
  is_active: boolean
  created_at: ISODateTime
  permissions: string[]
}

export type Distributor = {
  id: UUID
  name: string
  business_name: string
  phone: string
  email: string | null
  address: string | null
  city: string | null
  state: string | null
  gstin: string | null
  default_credit_limit: Decimal
  onboarding_status: OnboardingStatus
  is_active: boolean
  created_at: ISODateTime
  updated_at: ISODateTime
}

export type DistributorUpdate = Partial<
  Pick<Distributor, "name" | "business_name" | "email" | "address" | "city" | "state" | "gstin" | "default_credit_limit">
>

export type OnboardingStatus = "NOT_STARTED" | "IN_PROGRESS" | "COMPLETED"
export const ONBOARDING_STEPS = ["PROFILE", "CONFIGURATION", "PRODUCTS", "INVENTORY", "RETAILERS", "WHATSAPP", "REVIEW"] as const
export type OnboardingStep = (typeof ONBOARDING_STEPS)[number]

export type Onboarding = {
  status: OnboardingStatus
  step: OnboardingStep
  products: number
  stocked_products: number
  retailers: number
  whatsapp: WhatsAppStatus
  /** What must still be added before setup can be completed. */
  missing: ("PRODUCTS" | "INVENTORY" | "RETAILERS")[]
}

/** REQUESTED: an administrator still has to link the number. */
export type WhatsAppStatus = "NOT_CONNECTED" | "REQUESTED" | "CONNECTED" | "DISABLED"

export type WhatsAppChannel = {
  status: WhatsAppStatus
  phone: string | null
  connected_at: ISODateTime | null
  last_message_at: ISODateTime | null
  /** "console" simulates sending; "none" only stores replies. */
  sending: "none" | "kipps" | "console"
}

export type UnknownSender = { phone: string; message_count: number; last_message_at: ISODateTime }

export type RetailerPrice = { id: UUID; retailer_id: UUID; product_id: UUID; price: Decimal }

export type NotificationLanguage = "EN" | "HI" | "HINGLISH"

export type Retailer = {
  id: UUID
  distributor_id: UUID
  name: string
  phone: string
  address: string | null
  credit_limit: Decimal
  is_active: boolean
  notifications_opt_out: boolean
  preferred_language: NotificationLanguage | null
  created_at: ISODateTime
}

export type RetailerCreate = { name: string; phone: string; address?: string | null; credit_limit?: string }
export type RetailerUpdate = Partial<{
  name: string
  phone: string
  address: string | null
  credit_limit: string
  notifications_opt_out: boolean
  preferred_language: NotificationLanguage | null
}>

export type Category = {
  id: UUID
  distributor_id: UUID
  name: string
  description: string | null
  is_active: boolean
  created_at: ISODateTime
  updated_at: ISODateTime
}

export type Product = {
  id: UUID
  distributor_id: UUID
  category_id: UUID
  name: string
  sku: string
  brand: string | null
  unit: string
  base_price: Decimal
  is_active: boolean
  created_at: ISODateTime
  updated_at: ISODateTime
}

export type ProductCreate = {
  category_id: UUID
  name: string
  sku: string
  brand?: string | null
  unit: string
  base_price: string
}

export type Inventory = {
  id: UUID
  distributor_id: UUID
  product_id: UUID
  available_quantity: Decimal
  reserved_quantity: Decimal
  low_stock_threshold: Decimal | null
  created_at: ISODateTime
  updated_at: ISODateTime
}

export type MovementType = "STOCK_IN" | "STOCK_OUT" | "RESERVED" | "RELEASED" | "ADJUSTMENT"

export type StockMovement = {
  id: UUID
  distributor_id: UUID
  product_id: UUID
  order_id: UUID | null
  movement_type: MovementType
  quantity: Decimal
  reason: string
  created_at: ISODateTime
}

export const ORDER_STATUSES = [
  "RECEIVED",
  "NEEDS_CLARIFICATION",
  "PENDING_APPROVAL",
  "CONFIRMED",
  "PROCESSING",
  "DISPATCHED",
  "DELIVERED",
  "REJECTED",
  "CANCELLED",
] as const
export type OrderStatus = (typeof ORDER_STATUSES)[number]

export type Order = {
  id: UUID
  distributor_id: UUID
  retailer_id: UUID
  order_number: string
  status: OrderStatus
  total_amount: Decimal
  notes: string | null
  created_at: ISODateTime
  updated_at: ISODateTime
}

export type OrderItem = {
  id: UUID
  order_id: UUID
  product_id: UUID
  quantity: Decimal
  unit_price: Decimal
  subtotal: Decimal
  product_name_snapshot: string
}

export type OrderDetail = Order & { items: OrderItem[] }

export type TransactionType = "CREDIT" | "PAYMENT" | "ADJUSTMENT"

export type LedgerEntry = {
  id: UUID
  distributor_id: UUID
  retailer_id: UUID
  order_id: UUID | null
  transaction_type: TransactionType
  amount: Decimal
  description: string
  created_at: ISODateTime
}

export type RetailerBalance = {
  retailer_id: UUID
  outstanding_balance: Decimal
  credit_limit: Decimal
  available_credit: Decimal
}

export type ApprovalStatus = "PENDING" | "APPROVED" | "REJECTED"

export type Approval = {
  id: UUID
  distributor_id: UUID
  order_id: UUID
  requested_by: UUID
  approved_by: UUID | null
  status: ApprovalStatus
  reason: string
  created_at: ISODateTime
  updated_at: ISODateTime
}

export type ConversationStatus = "ACTIVE" | "CLOSED" | "HANDOFF" | "NEEDS_HUMAN"

export type Conversation = {
  id: UUID
  distributor_id: UUID
  retailer_id: UUID
  external_conversation_id: string | null
  channel: "WHATSAPP"
  status: ConversationStatus
  assigned_user_id: UUID | null
  last_message_at: ISODateTime | null
  created_at: ISODateTime
  updated_at: ISODateTime
}

export type ConversationEvent = {
  id: UUID
  conversation_id: UUID
  event_type: "CREATED" | "ASSIGNED" | "UNASSIGNED" | "HANDOFF" | "AI_RESUMED" | "CLOSED" | "AI_ESCALATED"
  actor_user_id: UUID | null
  from_status: ConversationStatus | null
  to_status: ConversationStatus
  reason: string | null
  created_at: ISODateTime
}

export type Message = {
  id: UUID
  conversation_id: UUID
  direction: "INBOUND" | "OUTBOUND"
  sender_type: "RETAILER" | "AI_AGENT" | "STAFF" | "SYSTEM"
  sender_user_id: UUID | null
  message_type: "TEXT" | "IMAGE" | "AUDIO" | "DOCUMENT" | "UNKNOWN"
  content: string | null
  media_url: string | null
  processing_status: "RECEIVED" | "PROCESSING" | "PROCESSED" | "FAILED"
  processing_error: string | null
  metadata: Record<string, unknown>
  created_at: ISODateTime
  processed_at: ISODateTime | null
}

export type DraftLine = {
  line_id: string
  product_mention: string | null
  unit_mention: string | null
  quantity: Decimal | null
  product_id: UUID | null
  product_name: string | null
  product_unit: string | null
  match_confidence: number | null
  unresolved_reason: string | null
  unit_price: Decimal | null
  subtotal: Decimal | null
  source: string
}

export type DraftIssue = {
  code?: string
  severity?: string
  message?: string
  line_id?: string | null
  question?: string
  [key: string]: unknown
}

export type OrderDraft = {
  id: UUID
  conversation_id: UUID
  retailer_id: UUID
  source_message_id: UUID | null
  status: "ACTIVE" | "CONFIRMED" | "PENDING_APPROVAL" | "CANCELLED"
  decision: string | null
  version: number
  lines: DraftLine[]
  clarifications: DraftIssue[]
  warnings: DraftIssue[]
  total_amount: Decimal | null
  notes: string | null
  order_id: UUID | null
  created_at: ISODateTime
  updated_at: ISODateTime
}

export type DomainEvent = {
  id: UUID
  event_type: string
  aggregate_type: string
  aggregate_id: UUID
  payload: Record<string, unknown>
  occurred_at: ISODateTime
}

export type NotificationItem = {
  id: UUID
  notification_type: string
  audience: string
  status: string
  title: string
  body: string | null
  entity_type: string | null
  entity_id: UUID | null
  read_at: ISODateTime | null
  created_at: ISODateTime
}

export type NotificationSettings = {
  retailer_notifications_enabled: boolean
  timezone: string
  quiet_hours_start: string | null
  quiet_hours_end: string | null
  default_language: NotificationLanguage
  approval_reminder_minutes: number | null
  processing_reminder_hours: number | null
  exception_followup_minutes: number | null
  payment_terms_days: number | null
  payment_reminder_days_before: number
  overdue_reminder_interval_days: number
  overdue_reminder_max: number
  quotation_followup_enabled: boolean
  /** null = the server's default */
  quotation_followup_delay_minutes: number | null
  quotation_validity_hours: number | null
}

/* ---- Dashboard analytics (/dashboard/*) ---- */

export type Overview = {
  as_of: ISODateTime
  timezone: string
  currency: string
  business_date: string
  orders_today: number
  orders_pending_confirmation: number
  orders_awaiting_approval: number
  orders_in_progress: number
  orders_delivered_today: number
  orders_requiring_attention: number
  conversations_requiring_attention: number
  sales_today: Decimal
  sales_this_week: Decimal
  sales_this_month: Decimal
  outstanding_credit: Decimal | null
  active_retailers: number
  active_products: number
  out_of_stock_products: number
  low_stock_products: number
  stale_order_hours: number
}

export type GroupBy = "day" | "week" | "month"

export type SalesPoint = { period_start: string; sales: Decimal; order_count: number; average_order_value: Decimal }

export type SalesAnalytics = {
  start_date: string
  end_date: string
  timezone: string
  currency: string
  group_by: GroupBy
  basis: "booked" | "delivered"
  definition: string
  total_sales: Decimal
  order_count: number
  average_order_value: Decimal
  series: SalesPoint[]
  previous_period: {
    start_date: string
    end_date: string
    total_sales: Decimal
    order_count: number
    average_order_value: Decimal
    sales_change_pct: Decimal | null
    order_count_change_pct: Decimal | null
  }
}

export type ProductDemand = {
  product_id: UUID
  name: string
  sku: string
  unit: string
  quantity: Decimal
  revenue: Decimal
  order_count: number
}

export type WaitingOrder = {
  order_id: UUID
  order_number: string
  retailer_id: UUID
  retailer_name: string
  total_amount: Decimal
  waiting_hours: Decimal | null
}

export type OrdersAnalytics = {
  start_date: string
  end_date: string
  group_by: GroupBy
  orders_by_status: Record<string, number>
  placed_orders: number
  booked_orders: number
  average_order_value: Decimal
  trend: { period_start: string; placed_orders: number; booked_orders: number; booked_value: Decimal }[]
  top_products_by_quantity: ProductDemand[]
  top_products_by_revenue: ProductDemand[]
  needing_clarification: { count: number; oldest: WaitingOrder[] }
  rejected_orders: number
  cancelled_orders: number
  rejection_and_cancellation_rate_pct: Decimal | null
  bottlenecks: {
    status: string
    open_orders: number
    average_hours_in_status: Decimal | null
    max_hours_in_status: Decimal | null
    over_threshold: number
  }[]
  stale_order_hours: number
  lead_times: {
    placed_to_confirmed_hours: Decimal | null
    confirmed_orders: number
    confirmed_to_dispatched_hours: Decimal | null
    dispatched_orders: number
    dispatched_to_delivered_hours: Decimal | null
    delivered_orders: number
  }
}

export type RetailerSummary = {
  retailer_id: UUID
  name: string
  is_active: boolean
  orders: number
  sales: Decimal
  average_order_value: Decimal
  last_order_at: ISODateTime | null
  lifetime_orders: number
  outstanding_balance: Decimal | null
  credit_limit: Decimal | null
}

export type RetailersAnalytics = {
  start_date: string
  end_date: string
  active_retailers: number
  top_by_sales: RetailerSummary[]
  top_by_order_count: RetailerSummary[]
  inactive: { days: number; count: number; retailers: RetailerSummary[] }
  retailers: { total: number; skip: number; limit: number; sort_by: string; items: RetailerSummary[] }
}

export type StockLevel = {
  product_id: UUID
  name: string
  sku: string
  unit: string
  available_quantity: Decimal
  reserved_quantity: Decimal
  low_stock_threshold: Decimal
  threshold_is_default: boolean
  tracked: boolean
}

export type InventoryAnalytics = {
  start_date: string
  end_date: string
  active_products: number
  out_of_stock: { count: number; products: StockLevel[] }
  low_stock: { count: number; products: StockLevel[] }
  stock_value_at_base_price: { available: Decimal; reserved: Decimal; total: Decimal; note: string }
  cost_valuation: { available: boolean; reason: string }
  highest_demand: ProductDemand[]
  stock_outs: { product_id: UUID; name: string; sku: string; stock_outs: number; last_stock_out_at: ISODateTime }[]
  slow_moving: {
    days: number
    sufficient_history: boolean
    count: number
    products: (StockLevel & { stock_value_at_base_price: Decimal })[]
  }
}

export type CreditRow = {
  retailer_id: UUID
  name: string
  is_active: boolean
  balance: Decimal
  credit_limit: Decimal
  utilization_pct: Decimal | null
  last_payment_at: ISODateTime | null
}

export type CreditAnalytics = {
  as_of: ISODateTime
  start_date: string
  end_date: string
  group_by: GroupBy
  total_outstanding: Decimal
  total_advances: Decimal
  net_balance: Decimal
  retailers_with_balance: number
  exceeding_limit: { count: number; retailers: CreditRow[] }
  approaching_limit: { count: number; retailers: CreditRow[]; threshold_pct: number }
  overdue: {
    available: boolean
    reason: string | null
    payment_terms_days: number | null
    total: Decimal | null
    count: number | null
    retailers: { retailer_id: UUID; name: string; balance: Decimal; overdue: Decimal }[]
  }
  exposure: { total: number; skip: number; limit: number; items: CreditRow[] }
  trend: { period_start: string; credit: Decimal; payments: Decimal; adjustments: Decimal; closing_balance: Decimal }[]
}

export type Insight = {
  id: string
  type: string
  severity: "critical" | "warning" | "info"
  title: string
  description: string
  related_entity_type: string | null
  related_entity_id: UUID | null
  created_at: ISODateTime
  rule: string
  metrics: Record<string, unknown>
}

export type Insights = {
  generated_at: ISODateTime
  total: number
  by_severity: Record<string, number>
  credit_insights_included: boolean
  items: Insight[]
}
