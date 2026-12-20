"use client"

import { useQuery } from "@tanstack/react-query"
import {
  AlertTriangleIcon,
  BoxesIcon,
  CheckCircle2Icon,
  IndianRupeeIcon,
  PackagePlusIcon,
  PlusIcon,
  ShoppingCartIcon,
  StoreIcon,
  TrendingUpIcon,
} from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { useMemo } from "react"

import { RankBarChart, TrendChart } from "@/components/charts/charts"
import { SetupBanner } from "@/components/business/setup-banner"
import { DataTable } from "@/components/common/data-table"
import { EmptyState } from "@/components/common/empty-state"
import { ErrorState } from "@/components/common/error-state"
import { CardSkeleton, TableSkeleton } from "@/components/common/loading-skeleton"
import { PageHeader } from "@/components/common/page-header"
import { Panel } from "@/components/common/panel"
import { StatCard } from "@/components/common/stat-card"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan, useMe } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { useRetailers } from "@/hooks/use-lookups"
import { analyticsApi } from "@/lib/api/analytics"
import { api } from "@/lib/api/client"
import { qk } from "@/lib/api/keys"
import { ordersApi } from "@/lib/api/orders"
import type { DomainEvent, Order } from "@/lib/api/types"
import { daysAgo, formatINR, formatPeriod, formatQty, humanize, isoDate, relativeTime } from "@/lib/format"

export function OverviewClient() {
  const router = useRouter()
  const can = useCan()
  const { data: me } = useMe()
  const retailers = useRetailers()

  const overview = useQuery({ queryKey: qk.overview, queryFn: analyticsApi.overview, refetchInterval: 120_000 })
  const range = { start_date: daysAgo(29), end_date: isoDate(new Date()), group_by: "day" as const }
  const sales = useQuery({ queryKey: qk.analytics("sales", range), queryFn: () => analyticsApi.sales(range) })
  const orders = useQuery({ queryKey: qk.analytics("orders", range), queryFn: () => analyticsApi.orders({ ...range, top: 5 }) })
  const stock = useQuery({ queryKey: qk.analytics("inventory", {}), queryFn: () => analyticsApi.inventory({ top: 5 }) })
  const recent = useQuery({ queryKey: qk.ordersList({ recent: 8 }), queryFn: () => ordersApi.recent(8) })
  const attention = useQuery({
    queryKey: qk.ordersList({ attention: true }),
    queryFn: async () => {
      const [a, b, c] = await Promise.all([
        ordersApi.recent(5, { status: "PENDING_APPROVAL" }),
        ordersApi.recent(5, { status: "NEEDS_CLARIFICATION" }),
        ordersApi.recent(5, { status: "RECEIVED" }),
      ])
      return [...a, ...b, ...c]
    },
  })
  const activity = useQuery({
    queryKey: ["events", "recent"],
    queryFn: () => api.get<DomainEvent[]>("/events/", { limit: 10 }),
  })

  const o = overview.data
  const retailerName = (id: string) => retailers.byId.get(id)?.name ?? "—"

  const statusData = useMemo(
    () =>
      Object.entries(orders.data?.orders_by_status ?? {})
        .filter(([, n]) => n > 0)
        .sort((a, b) => b[1] - a[1])
        .map(([status, n]) => ({ name: humanize(status), orders: n })),
    [orders.data],
  )

  const lowStock = [...(stock.data?.out_of_stock.products ?? []), ...(stock.data?.low_stock.products ?? [])].slice(0, 8)

  const orderRow = (order: Order) => ({ onClick: () => router.push(`/dashboard/orders?id=${order.id}`) })

  return (
    <div className="space-y-6">
      <PageHeader
        title={me ? `Namaste, ${me.name.split(" ")[0]}` : "Dashboard"}
        description={o ? `Business date ${o.business_date} · ${o.timezone}` : "Today’s orders, stock and credit at a glance."}
        actions={
          <>
            {can(PERM.ordersWrite) ? (
              <Button asChild>
                <Link href="/dashboard/orders?new=1">
                  <PlusIcon /> Create order
                </Link>
              </Button>
            ) : null}
            {can(PERM.retailersWrite) ? (
              <Button variant="outline" asChild>
                <Link href="/dashboard/retailers?new=1">
                  <StoreIcon /> Add retailer
                </Link>
              </Button>
            ) : null}
            {can(PERM.catalogWrite) ? (
              <Button variant="outline" asChild>
                <Link href="/dashboard/products?new=1">
                  <PackagePlusIcon /> Add product
                </Link>
              </Button>
            ) : null}
            <Button variant="outline" asChild>
              <Link href="/dashboard/inventory">
                <BoxesIcon /> View inventory
              </Link>
            </Button>
          </>
        }
      />

      <SetupBanner />

      {overview.error ? (
        <Panel>
          <ErrorState error={overview.error} onRetry={() => overview.refetch()} />
        </Panel>
      ) : (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
          <StatCard
            label="Today's orders"
            icon={ShoppingCartIcon}
            loading={overview.isLoading}
            value={o?.orders_today ?? "—"}
            hint={o ? `${o.orders_pending_confirmation} awaiting confirmation` : undefined}
            href="/dashboard/orders"
          />
          <StatCard
            label="Today's sales"
            icon={TrendingUpIcon}
            loading={overview.isLoading}
            value={o ? formatINR(o.sales_today) : "—"}
            hint={o ? `This month ${formatINR(o.sales_this_month, { compact: true })}` : undefined}
            href="/dashboard/analytics"
          />
          <StatCard
            label="Pending approvals"
            icon={CheckCircle2Icon}
            loading={overview.isLoading}
            value={o?.orders_awaiting_approval ?? "—"}
            tone={o && o.orders_awaiting_approval > 0 ? "warning" : "default"}
            hint="Orders over credit limit"
            href="/dashboard/approvals"
          />
          <StatCard
            label="Low stock products"
            icon={AlertTriangleIcon}
            loading={overview.isLoading}
            value={o?.low_stock_products ?? "—"}
            tone={o && o.out_of_stock_products > 0 ? "danger" : o && o.low_stock_products > 0 ? "warning" : "default"}
            hint={o ? `${o.out_of_stock_products} out of stock` : undefined}
            href="/dashboard/inventory"
          />
          <StatCard
            label="Outstanding credit"
            icon={IndianRupeeIcon}
            loading={overview.isLoading}
            value={o ? (o.outstanding_credit === null ? "Restricted" : formatINR(o.outstanding_credit, { compact: true })) : "—"}
            hint={o?.outstanding_credit === null ? "Owner access required" : "Across all retailers"}
            href={o?.outstanding_credit === null ? undefined : "/dashboard/credit"}
          />
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-5">
        <Panel
          className="lg:col-span-3"
          title="Sales trend"
          description={sales.data ? `Booked sales, last 30 days · total ${formatINR(sales.data.total_sales)}` : "Booked sales, last 30 days"}
          bodyClassName="p-4"
        >
          {sales.isLoading ? (
            <CardSkeleton height={240} />
          ) : sales.error ? (
            <ErrorState error={sales.error} onRetry={() => sales.refetch()} />
          ) : sales.data && sales.data.order_count === 0 ? (
            <EmptyState title="No booked sales in the last 30 days" description="Confirmed orders appear here." />
          ) : (
            <TrendChart
              area
              data={(sales.data?.series ?? []).map((p) => ({ period: p.period_start, sales: Number(p.sales) }))}
              xKey="period"
              xFormat={(v) => formatPeriod(v)}
              yFormat={(v) => formatINR(v, { compact: true })}
              series={[{ key: "sales", label: "Sales", format: (v) => formatINR(v) }]}
            />
          )}
        </Panel>
        <Panel className="lg:col-span-2" title="Orders by status" description="Orders placed in the last 30 days" bodyClassName="p-4">
          {orders.isLoading ? (
            <CardSkeleton height={240} />
          ) : orders.error ? (
            <ErrorState error={orders.error} onRetry={() => orders.refetch()} />
          ) : statusData.length === 0 ? (
            <EmptyState title="No orders in the last 30 days" />
          ) : (
            <RankBarChart data={statusData} series={{ key: "orders", label: "Orders" }} />
          )}
        </Panel>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel
          title="Orders requiring attention"
          description="Waiting for confirmation, clarification or approval"
          actions={
            <Button variant="link" size="sm" asChild>
              <Link href="/dashboard/orders">All orders</Link>
            </Button>
          }
        >
          <DataTable
            caption="Orders requiring attention"
            rows={attention.data}
            rowKey={(r) => r.id}
            loading={attention.isLoading}
            error={attention.error}
            onRetry={() => attention.refetch()}
            onRowClick={(r) => orderRow(r).onClick()}
            empty={<EmptyState icon={CheckCircle2Icon} title="Nothing waiting" description="No orders need a decision right now." />}
            columns={[
              { key: "no", header: "Order", cell: (r) => <span className="font-medium">{r.order_number}</span> },
              { key: "retailer", header: "Retailer", cell: (r) => retailerName(r.retailer_id), className: "max-w-40 truncate" },
              { key: "status", header: "Status", cell: (r) => <StatusBadge status={r.status} /> },
              { key: "age", header: "Placed", cell: (r) => relativeTime(r.created_at), hideBelow: "sm" },
            ]}
          />
        </Panel>

        <Panel
          title="Low stock alerts"
          description={stock.data ? `${stock.data.out_of_stock.count} out of stock · ${stock.data.low_stock.count} low` : undefined}
          actions={
            <Button variant="link" size="sm" asChild>
              <Link href="/dashboard/inventory">Inventory</Link>
            </Button>
          }
        >
          <DataTable
            caption="Low stock products"
            rows={lowStock}
            rowKey={(r) => r.product_id}
            loading={stock.isLoading}
            error={stock.error}
            onRetry={() => stock.refetch()}
            empty={<EmptyState icon={BoxesIcon} title="Stock levels look healthy" description="No product is at or below its low-stock threshold." />}
            columns={[
              { key: "name", header: "Product", cell: (r) => <span className="font-medium">{r.name}</span>, className: "max-w-48 truncate" },
              { key: "sku", header: "SKU", cell: (r) => <span className="text-muted-foreground">{r.sku}</span>, hideBelow: "sm" },
              { key: "avail", header: "Available", align: "right", cell: (r) => `${formatQty(r.available_quantity)} ${r.unit}` },
              {
                key: "state",
                header: "",
                cell: (r) => <StatusBadge status={Number(r.available_quantity) <= 0 ? "OUT_OF_STOCK" : "LOW_STOCK"} />,
              },
            ]}
          />
        </Panel>

        <Panel
          title="Recent orders"
          actions={
            <Button variant="link" size="sm" asChild>
              <Link href="/dashboard/orders">View all</Link>
            </Button>
          }
        >
          <DataTable
            caption="Recent orders"
            rows={recent.data}
            rowKey={(r) => r.id}
            loading={recent.isLoading}
            error={recent.error}
            onRetry={() => recent.refetch()}
            onRowClick={(r) => orderRow(r).onClick()}
            empty={<EmptyState icon={ShoppingCartIcon} title="No orders yet" description="Orders from WhatsApp or created here will show up." />}
            columns={[
              { key: "no", header: "Order", cell: (r) => <span className="font-medium">{r.order_number}</span> },
              { key: "retailer", header: "Retailer", cell: (r) => retailerName(r.retailer_id), className: "max-w-40 truncate" },
              { key: "status", header: "Status", cell: (r) => <StatusBadge status={r.status} /> },
              { key: "total", header: "Total", align: "right", cell: (r) => formatINR(r.total_amount) },
            ]}
          />
        </Panel>

        <Panel title="Recent activity" description="Latest business events recorded by the platform">
          {activity.isLoading ? (
            <TableSkeleton rows={6} columns={2} />
          ) : activity.error ? (
            <ErrorState error={activity.error} onRetry={() => activity.refetch()} />
          ) : !activity.data?.length ? (
            <EmptyState title="No activity yet" />
          ) : (
            <ul className="divide-y">
              {activity.data.map((e) => (
                <li key={e.id} className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm">
                  <span className="min-w-0 truncate">
                    {humanize(e.event_type.replace(/\./g, " "))}
                    <span className="text-muted-foreground"> · {humanize(e.aggregate_type)}</span>
                  </span>
                  <span className="shrink-0 text-xs text-muted-foreground">{relativeTime(e.occurred_at)}</span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>
    </div>
  )
}
