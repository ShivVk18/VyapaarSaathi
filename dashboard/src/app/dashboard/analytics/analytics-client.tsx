"use client"

import { useQuery } from "@tanstack/react-query"
import { useState } from "react"

import { ColumnChart, RankBarChart, TrendChart } from "@/components/charts/charts"
import { EmptyState } from "@/components/common/empty-state"
import { ErrorState } from "@/components/common/error-state"
import { CardSkeleton } from "@/components/common/loading-skeleton"
import { PageHeader } from "@/components/common/page-header"
import { KeyValue, Panel } from "@/components/common/panel"
import { StatCard } from "@/components/common/stat-card"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { analyticsApi } from "@/lib/api/analytics"
import { qk } from "@/lib/api/keys"
import type { GroupBy } from "@/lib/api/types"
import { daysAgo, formatDate, formatINR, formatPct, formatPeriod, formatQty, isoDate } from "@/lib/format"

const PRESETS = [
  { days: 7, label: "7 days" },
  { days: 30, label: "30 days" },
  { days: 90, label: "90 days" },
  { days: 365, label: "12 months" },
]

function Section({ q, height = 240, empty, children }: { q: { isLoading: boolean; error: unknown; refetch: () => unknown }; height?: number; empty?: string | false; children: React.ReactNode }) {
  if (q.isLoading) return <CardSkeleton height={height} />
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />
  if (empty) return <EmptyState title={empty} />
  return <>{children}</>
}

export function AnalyticsClient() {
  const can = useCan()
  const today = isoDate(new Date())
  const [start, setStart] = useState(daysAgo(29))
  const [end, setEnd] = useState(today)
  const [groupBy, setGroupBy] = useState<GroupBy>("day")
  const [basis, setBasis] = useState<"booked" | "delivered">("booked")

  const spanDays = Math.round((new Date(end).getTime() - new Date(start).getTime()) / 86_400_000) + 1
  const rangeError = !start || !end ? "Choose both dates." : start > end ? "Start must be on or before end." : spanDays > 731 ? "Choose at most two years." : groupBy === "day" && spanDays > 366 ? "Daily grouping covers at most a year; use weekly or monthly." : null
  const range = { start_date: start, end_date: end, group_by: groupBy }
  const enabled = !rangeError

  const sales = useQuery({ queryKey: qk.analytics("sales", { ...range, basis }), queryFn: () => analyticsApi.sales({ ...range, basis }), enabled })
  const orders = useQuery({ queryKey: qk.analytics("orders", range), queryFn: () => analyticsApi.orders({ ...range, top: 10 }), enabled })
  const retailers = useQuery({ queryKey: qk.analytics("retailers", range), queryFn: () => analyticsApi.retailers({ ...range, top: 10, limit: 1 }), enabled })
  const inventory = useQuery({ queryKey: qk.analytics("inventory", range), queryFn: () => analyticsApi.inventory({ ...range, top: 10 }), enabled })
  const credit = useQuery({ queryKey: qk.analytics("credit", range), queryFn: () => analyticsApi.credit({ ...range, top: 10, limit: 10 }), enabled: enabled && can(PERM.creditRead) })
  const insights = useQuery({ queryKey: qk.analytics("insights"), queryFn: () => analyticsApi.insights(20) })

  const s = sales.data
  const o = orders.data
  const pf = (v: string) => formatPeriod(v, groupBy)

  return (
    <div className="space-y-5">
      <PageHeader title="Analytics" description={s ? `${formatDate(s.start_date)} – ${formatDate(s.end_date)} · ${s.timezone}` : "Sales, orders, retailers, stock and credit over time."} />

      <div className="flex flex-wrap items-end gap-2 rounded-lg border bg-card p-3">
        <div className="flex flex-wrap gap-1" role="group" aria-label="Date range presets">
          {PRESETS.map((p) => {
            const active = end === today && start === daysAgo(p.days - 1)
            return (
              <Button
                key={p.days}
                size="sm"
                variant={active ? "default" : "outline"}
                aria-pressed={active}
                onClick={() => {
                  setStart(daysAgo(p.days - 1))
                  setEnd(today)
                  setGroupBy(p.days > 120 ? "month" : p.days > 45 ? "week" : "day")
                }}
              >
                {p.label}
              </Button>
            )
          })}
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="a-start" className="text-xs text-muted-foreground">
            From
          </Label>
          <Input id="a-start" type="date" value={start} max={end} onChange={(e) => setStart(e.target.value)} className="w-40" />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="a-end" className="text-xs text-muted-foreground">
            To
          </Label>
          <Input id="a-end" type="date" value={end} min={start} max={today} onChange={(e) => setEnd(e.target.value)} className="w-40" />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="a-group" className="text-xs text-muted-foreground">
            Group by
          </Label>
          <Select value={groupBy} onValueChange={(v) => setGroupBy(v as GroupBy)}>
            <SelectTrigger id="a-group" className="w-32">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="day">Day</SelectItem>
              <SelectItem value="week">Week</SelectItem>
              <SelectItem value="month">Month</SelectItem>
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="a-basis" className="text-xs text-muted-foreground">
            Count sales when
          </Label>
          <Select value={basis} onValueChange={(v) => setBasis(v as "booked" | "delivered")}>
            <SelectTrigger id="a-basis" className="w-36">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="booked">Confirmed</SelectItem>
              <SelectItem value="delivered">Delivered</SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>
      {rangeError ? (
        <p role="alert" className="text-sm text-destructive">
          {rangeError}
        </p>
      ) : null}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Sales" loading={sales.isLoading} value={s ? formatINR(s.total_sales) : "—"} hint={s ? <Change pct={s.previous_period.sales_change_pct} /> : undefined} />
        <StatCard label="Orders" loading={sales.isLoading} value={s?.order_count ?? "—"} hint={s ? <Change pct={s.previous_period.order_count_change_pct} /> : undefined} />
        <StatCard label="Average order" loading={sales.isLoading} value={s ? formatINR(s.average_order_value) : "—"} />
        <StatCard label="Rejected or cancelled" loading={orders.isLoading} value={o ? formatPct(o.rejection_and_cancellation_rate_pct) : "—"} hint={o ? `${o.rejected_orders} rejected · ${o.cancelled_orders} cancelled` : undefined} />
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        <Panel title="Revenue trend" description={s?.definition} bodyClassName="p-4">
          <Section q={sales} empty={s && s.order_count === 0 ? "No sales in this period" : false}>
            <TrendChart
              area
              data={(s?.series ?? []).map((p) => ({ period: p.period_start, sales: Number(p.sales) }))}
              xKey="period"
              xFormat={pf}
              yFormat={(v) => formatINR(v, { compact: true })}
              series={[{ key: "sales", label: "Sales", format: (v) => formatINR(v) }]}
            />
          </Section>
        </Panel>
        <Panel title="Orders trend" description="Orders placed vs. confirmed in each period" bodyClassName="p-4">
          <Section q={orders} empty={o && o.placed_orders === 0 ? "No orders in this period" : false}>
            <ColumnChart
              data={(o?.trend ?? []).map((t) => ({ period: t.period_start, placed: t.placed_orders, booked: t.booked_orders }))}
              xKey="period"
              xFormat={pf}
              series={[
                { key: "placed", label: "Placed" },
                { key: "booked", label: "Confirmed" },
              ]}
            />
          </Section>
        </Panel>
        <Panel title="Top products by revenue" bodyClassName="p-4">
          <Section q={orders} empty={o && o.top_products_by_revenue.length === 0 ? "No product sales in this period" : false}>
            <RankBarChart
              data={(o?.top_products_by_revenue ?? []).map((p) => ({ name: p.name, revenue: Number(p.revenue) }))}
              series={{ key: "revenue", label: "Revenue", format: (v) => formatINR(v) }}
              valueFormat={(v) => formatINR(v, { compact: true })}
            />
          </Section>
        </Panel>
        <Panel title="Top retailers by sales" bodyClassName="p-4">
          <Section q={retailers} empty={retailers.data && retailers.data.top_by_sales.length === 0 ? "No retailer sales in this period" : false}>
            <RankBarChart
              data={(retailers.data?.top_by_sales ?? []).map((r) => ({ name: r.name, sales: Number(r.sales) }))}
              series={{ key: "sales", label: "Sales", format: (v) => formatINR(v) }}
              valueFormat={(v) => formatINR(v, { compact: true })}
            />
          </Section>
        </Panel>
        <Panel title="Retailer order frequency" description="Most orders placed in this period" bodyClassName="p-4">
          <Section q={retailers} empty={retailers.data && retailers.data.top_by_order_count.length === 0 ? "No orders in this period" : false}>
            <RankBarChart data={(retailers.data?.top_by_order_count ?? []).map((r) => ({ name: r.name, orders: r.orders }))} series={{ key: "orders", label: "Orders" }} />
            {retailers.data ? (
              <p className="mt-2 text-xs text-muted-foreground">
                {retailers.data.inactive.count} retailers haven’t ordered in {retailers.data.inactive.days} days.
              </p>
            ) : null}
          </Section>
        </Panel>
        <Panel title="Top products by quantity" bodyClassName="p-4">
          <Section q={orders} empty={o && o.top_products_by_quantity.length === 0 ? "No product sales in this period" : false}>
            <div className="divide-y rounded-md border">
              {(o?.top_products_by_quantity ?? []).map((p) => (
                <div key={p.product_id} className="flex items-center justify-between gap-3 px-3 py-2 text-sm">
                  <span className="min-w-0 truncate">{p.name}</span>
                  <span className="tabular shrink-0 text-muted-foreground">
                    {formatQty(p.quantity)} {p.unit} · {p.order_count} orders
                  </span>
                </div>
              ))}
            </div>
          </Section>
        </Panel>
      </div>

      <div className="grid gap-4 xl:grid-cols-3">
        <Panel title="Inventory insights" bodyClassName="p-4">
          <Section q={inventory}>
            {inventory.data ? (
              <>
                <dl className="divide-y rounded-md border px-3">
                  <KeyValue label="Out of stock">{inventory.data.out_of_stock.count}</KeyValue>
                  <KeyValue label="Low stock">{inventory.data.low_stock.count}</KeyValue>
                  <KeyValue label="Stock value at base price">{formatINR(inventory.data.stock_value_at_base_price.total)}</KeyValue>
                  <KeyValue label={`No sales in ${inventory.data.slow_moving.days} days`}>
                    {inventory.data.slow_moving.sufficient_history ? inventory.data.slow_moving.count : "Not enough history"}
                  </KeyValue>
                </dl>
                <p className="mt-2 text-xs text-muted-foreground">{inventory.data.stock_value_at_base_price.note}</p>
                {inventory.data.stock_outs.length ? (
                  <>
                    <p className="mt-4 mb-1 text-xs font-medium text-muted-foreground uppercase">Most frequent stock-outs</p>
                    <ul className="divide-y rounded-md border text-sm">
                      {inventory.data.stock_outs.slice(0, 5).map((p) => (
                        <li key={p.product_id} className="flex justify-between gap-2 px-3 py-1.5">
                          <span className="truncate">{p.name}</span>
                          <span className="tabular shrink-0 text-muted-foreground">{p.stock_outs}×</span>
                        </li>
                      ))}
                    </ul>
                  </>
                ) : null}
              </>
            ) : null}
          </Section>
        </Panel>

        <Panel title="Credit exposure" bodyClassName="p-4">
          {!can(PERM.creditRead) ? (
            <EmptyState title="Visible to the owner" description="Credit analytics need owner access." />
          ) : (
            <Section q={credit}>
              {credit.data ? (
                <>
                  <dl className="mb-3 divide-y rounded-md border px-3">
                    <KeyValue label="Outstanding">{formatINR(credit.data.total_outstanding)}</KeyValue>
                    <KeyValue label="Advances held">{formatINR(credit.data.total_advances)}</KeyValue>
                    <KeyValue label="Over limit">{credit.data.exceeding_limit.count}</KeyValue>
                  </dl>
                  <TrendChart
                    height={160}
                    data={credit.data.trend.map((t) => ({ period: t.period_start, balance: Number(t.closing_balance) }))}
                    xKey="period"
                    xFormat={pf}
                    yFormat={(v) => formatINR(v, { compact: true })}
                    series={[{ key: "balance", label: "Outstanding", format: (v) => formatINR(v) }]}
                  />
                </>
              ) : null}
            </Section>
          )}
        </Panel>

        <Panel title="Insights" description="Rule-based checks on your live data; each shows the rule that triggered it." bodyClassName="p-0">
          <Section q={insights} empty={insights.data && insights.data.items.length === 0 ? "No issues detected right now" : false}>
            <ul className="max-h-96 divide-y overflow-y-auto">
              {insights.data?.items.map((i) => (
                <li key={i.id} className="px-4 py-2.5">
                  <div className="flex items-start justify-between gap-2">
                    <p className="text-sm font-medium">{i.title}</p>
                    <StatusBadge status={i.severity} />
                  </div>
                  <p className="mt-0.5 text-xs text-muted-foreground">{i.description}</p>
                  <p className="mt-1 text-[11px] text-muted-foreground">Rule: <code className="font-mono">{i.rule}</code></p>
                </li>
              ))}
            </ul>
          </Section>
        </Panel>
      </div>
    </div>
  )
}

function Change({ pct }: { pct: string | null }) {
  if (pct === null) return <span>No previous-period data</span>
  const n = Number(pct)
  return (
    <span className={n > 0 ? "text-success" : n < 0 ? "text-destructive" : undefined}>
      {n > 0 ? "▲" : n < 0 ? "▼" : ""} {formatPct(Math.abs(n))} vs previous period
    </span>
  )
}
