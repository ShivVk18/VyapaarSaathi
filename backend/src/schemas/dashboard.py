"""
Dashboard responses. Money is a decimal string with 2 places (INR),
quantities with 3. Credit fields are null for users without credit:read.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel


class _Out(BaseModel):
    pass


class Overview(_Out):
    as_of: datetime
    timezone: str
    currency: str
    business_date: date
    orders_today: int
    orders_pending_confirmation: int
    orders_awaiting_approval: int
    orders_in_progress: int
    orders_delivered_today: int
    orders_requiring_attention: int
    conversations_requiring_attention: int
    sales_today: Decimal
    sales_this_week: Decimal
    sales_this_month: Decimal
    outstanding_credit: Decimal | None
    active_retailers: int
    active_products: int
    out_of_stock_products: int
    low_stock_products: int
    stale_order_hours: int


class SalesPoint(_Out):
    period_start: date
    sales: Decimal
    order_count: int
    average_order_value: Decimal


class PreviousPeriod(_Out):
    start_date: date
    end_date: date
    total_sales: Decimal
    order_count: int
    average_order_value: Decimal
    sales_change_pct: Decimal | None
    order_count_change_pct: Decimal | None


class SalesFilters(_Out):
    retailer_id: UUID | None
    product_id: UUID | None
    category_id: UUID | None


class Sales(_Out):
    start_date: date
    end_date: date
    timezone: str
    currency: str
    group_by: Literal["day", "week", "month"]
    basis: Literal["booked", "delivered"]
    definition: str
    filters: SalesFilters
    total_sales: Decimal
    order_count: int
    average_order_value: Decimal
    series: list[SalesPoint]
    previous_period: PreviousPeriod
    generated_at: datetime


class ProductDemand(_Out):
    product_id: UUID
    name: str
    sku: str
    unit: str
    quantity: Decimal
    revenue: Decimal
    order_count: int


class OrderTrendPoint(_Out):
    period_start: date
    placed_orders: int
    booked_orders: int
    booked_value: Decimal


class WaitingOrder(_Out):
    order_id: UUID
    order_number: str
    retailer_id: UUID
    retailer_name: str
    total_amount: Decimal
    waiting_hours: Decimal | None


class Clarifications(_Out):
    count: int
    oldest: list[WaitingOrder]


class Bottleneck(_Out):
    status: str
    open_orders: int
    average_hours_in_status: Decimal | None
    max_hours_in_status: Decimal | None
    over_threshold: int


class LeadTimes(_Out):
    placed_to_confirmed_hours: Decimal | None
    confirmed_orders: int
    confirmed_to_dispatched_hours: Decimal | None
    dispatched_orders: int
    dispatched_to_delivered_hours: Decimal | None
    delivered_orders: int


class Orders(_Out):
    start_date: date
    end_date: date
    timezone: str
    currency: str
    group_by: str
    orders_by_status: dict[str, int]
    placed_orders: int
    booked_orders: int
    average_order_value: Decimal
    trend: list[OrderTrendPoint]
    top_products_by_quantity: list[ProductDemand]
    top_products_by_revenue: list[ProductDemand]
    needing_clarification: Clarifications
    rejected_orders: int
    cancelled_orders: int
    rejection_and_cancellation_rate_pct: Decimal | None
    bottlenecks: list[Bottleneck]
    stale_order_hours: int
    lead_times: LeadTimes
    generated_at: datetime


class RetailerSummary(_Out):
    retailer_id: UUID
    name: str
    is_active: bool
    orders: int
    sales: Decimal
    average_order_value: Decimal
    last_order_at: datetime | None
    lifetime_orders: int
    outstanding_balance: Decimal | None
    credit_limit: Decimal | None


class InactiveRetailers(_Out):
    days: int
    count: int
    retailers: list[RetailerSummary]


class RetailerPage(_Out):
    total: int
    skip: int
    limit: int
    sort_by: str
    items: list[RetailerSummary]


class Retailers(_Out):
    start_date: date
    end_date: date
    timezone: str
    currency: str
    active_retailers: int
    top_by_sales: list[RetailerSummary]
    top_by_order_count: list[RetailerSummary]
    inactive: InactiveRetailers
    retailers: RetailerPage
    generated_at: datetime


class StockLevel(_Out):
    product_id: UUID
    name: str
    sku: str
    unit: str
    available_quantity: Decimal
    reserved_quantity: Decimal
    low_stock_threshold: Decimal
    threshold_is_default: bool
    tracked: bool


class SlowMover(StockLevel):
    stock_value_at_base_price: Decimal


class StockList(_Out):
    count: int
    products: list[StockLevel]


class StockValue(_Out):
    available: Decimal
    reserved: Decimal
    total: Decimal
    note: str


class Unavailable(_Out):
    available: bool
    reason: str


class StockOut(_Out):
    product_id: UUID
    name: str
    sku: str
    stock_outs: int
    last_stock_out_at: datetime


class SlowMoving(_Out):
    days: int
    sufficient_history: bool
    count: int
    products: list[SlowMover]


class InventoryAnalytics(_Out):
    start_date: date
    end_date: date
    timezone: str
    currency: str
    active_products: int
    out_of_stock: StockList
    low_stock: StockList
    stock_value_at_base_price: StockValue
    cost_valuation: Unavailable
    highest_demand: list[ProductDemand]
    stock_outs: list[StockOut]
    slow_moving: SlowMoving
    generated_at: datetime


class CreditRow(_Out):
    retailer_id: UUID
    name: str
    is_active: bool
    balance: Decimal
    credit_limit: Decimal
    utilization_pct: Decimal | None
    last_payment_at: datetime | None


class CreditList(_Out):
    count: int
    retailers: list[CreditRow]


class ApproachingList(CreditList):
    threshold_pct: int


class OverdueRow(_Out):
    retailer_id: UUID
    name: str
    balance: Decimal
    overdue: Decimal


class Overdue(_Out):
    available: bool
    reason: str | None
    payment_terms_days: int | None
    total: Decimal | None
    count: int | None
    retailers: list[OverdueRow]


class CreditPage(_Out):
    total: int
    skip: int
    limit: int
    items: list[CreditRow]


class CreditTrendPoint(_Out):
    period_start: date
    credit: Decimal
    payments: Decimal
    adjustments: Decimal
    closing_balance: Decimal


class Credit(_Out):
    as_of: datetime
    start_date: date
    end_date: date
    timezone: str
    currency: str
    group_by: str
    total_outstanding: Decimal
    total_advances: Decimal
    net_balance: Decimal
    retailers_with_balance: int
    exceeding_limit: CreditList
    approaching_limit: ApproachingList
    overdue: Overdue
    exposure: CreditPage
    trend: list[CreditTrendPoint]
    generated_at: datetime


class Insight(_Out):
    id: str
    type: str
    severity: Literal["critical", "warning", "info"]
    title: str
    description: str
    related_entity_type: str | None
    related_entity_id: UUID | None
    created_at: datetime
    rule: str
    metrics: dict[str, Any]


class Insights(_Out):
    generated_at: datetime
    total: int
    by_severity: dict[str, int]
    skip: int
    limit: int
    credit_insights_included: bool
    items: list[Insight]


class ConversionPoint(_Out):
    period_start: date
    quotations: int
    converted: int
    quoted_value: Decimal
    converted_value: Decimal


class OpenQuotations(_Out):
    count: int
    value: Decimal


class Conversions(_Out):
    start_date: date
    end_date: date
    timezone: str
    currency: str
    group_by: str
    inquiries: int
    inquiries_by_status: dict[str, int]
    quotations: int
    quotations_by_status: dict[str, int]
    quoted_value: Decimal
    converted_value: Decimal
    acceptance_rate_pct: Decimal | None
    conversion_rate_pct: Decimal | None
    average_hours_to_accept: Decimal | None
    followups_sent: int
    accepted_after_followup: int
    awaiting_reply: OpenQuotations
    pending_followups: int
    needing_attention: int
    trend: list[ConversionPoint]
    generated_at: datetime
