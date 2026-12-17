"use client"

import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { PlusIcon, ShoppingCartIcon } from "lucide-react"
import { usePathname, useRouter, useSearchParams } from "next/navigation"
import { useMemo, useState } from "react"

import { DataTable, Pager } from "@/components/common/data-table"
import { EmptyState } from "@/components/common/empty-state"
import { FilterBar, FilterSelect } from "@/components/common/filter-bar"
import { PageHeader } from "@/components/common/page-header"
import { Panel } from "@/components/common/panel"
import { SearchInput } from "@/components/common/search-input"
import { StatusBadge } from "@/components/common/status-badge"
import { CreateOrderDialog } from "@/components/orders/create-order-dialog"
import { OrderDrawer } from "@/components/orders/order-drawer"
import { PERM, useCan } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useRetailers } from "@/hooks/use-lookups"
import { qk } from "@/lib/api/keys"
import { ordersApi } from "@/lib/api/orders"
import { ORDER_STATUSES, type OrderStatus } from "@/lib/api/types"
import { formatDateTime, formatINR, humanize } from "@/lib/format"
import { ATTENTION } from "@/lib/order-rules"

const PAGE_SIZE = 25

/** Local calendar day → ISO instant at local midnight (backend filters on timestamptz). */
function dayStart(date: string, addDays = 0): string | undefined {
  if (!date) return undefined
  const d = new Date(`${date}T00:00:00`)
  d.setDate(d.getDate() + addDays)
  return d.toISOString()
}

export function OrdersClient() {
  const router = useRouter()
  const pathname = usePathname()
  const params = useSearchParams()
  const can = useCan()
  const retailers = useRetailers()

  const [status, setStatus] = useState(params.get("status") ?? "")
  const [retailerId, setRetailerId] = useState(params.get("retailer") ?? "")
  const [from, setFrom] = useState("")
  const [to, setTo] = useState("")
  const [search, setSearch] = useState("")
  const [page, setPage] = useState(0)
  const [createOpen, setCreateOpen] = useState(params.get("new") === "1")
  const selectedId = params.get("id")

  const setSelected = (id: string | null) => {
    const next = new URLSearchParams(params.toString())
    next.delete("new")
    if (id) next.set("id", id)
    else next.delete("id")
    const qs = next.toString()
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false })
  }

  const filters = {
    status: (status || undefined) as OrderStatus | undefined,
    retailer_id: retailerId || undefined,
    created_from: dayStart(from),
    created_to: dayStart(to, 1),
  }
  const dateError = from && to && from > to ? "‘From’ must be on or before ‘To’." : null

  const list = useQuery({
    queryKey: qk.ordersList({ ...filters, page }),
    queryFn: ({ signal }) => ordersApi.list(page, PAGE_SIZE, filters, signal),
    placeholderData: keepPreviousData,
    enabled: !dateError,
  })

  const rows = useMemo(() => {
    const needle = search.trim().toLowerCase()
    const all = list.data?.rows ?? []
    if (!needle) return all
    return all.filter(
      (o) =>
        o.order_number.toLowerCase().includes(needle) ||
        (retailers.byId.get(o.retailer_id)?.name.toLowerCase().includes(needle) ?? false),
    )
  }, [list.data, search, retailers.byId])

  const resetPage = <T,>(fn: (v: T) => void) => (v: T) => {
    fn(v)
    setPage(0)
  }
  const anyFilter = !!(status || retailerId || from || to || search)

  return (
    <div className="space-y-4">
      <PageHeader
        title="Orders"
        description="Orders from WhatsApp and staff, newest first."
        actions={
          can(PERM.ordersWrite) ? (
            <Button onClick={() => setCreateOpen(true)}>
              <PlusIcon /> Create order
            </Button>
          ) : null
        }
      />

      <FilterBar
        canReset={anyFilter}
        onReset={() => {
          setStatus("")
          setRetailerId("")
          setFrom("")
          setTo("")
          setSearch("")
          setPage(0)
        }}
      >
        <div className="flex flex-col gap-1">
          <Label className="text-xs text-muted-foreground" htmlFor="order-search">
            Search this page
          </Label>
          <SearchInput id="order-search" label="Search orders on this page by number or retailer" value={search} onChange={setSearch} placeholder="Order no. or retailer" />
        </div>
        <FilterSelect
          label="Status"
          value={status}
          onChange={resetPage(setStatus)}
          allLabel="All statuses"
          options={ORDER_STATUSES.map((s) => ({ value: s, label: humanize(s) }))}
        />
        <FilterSelect
          label="Retailer"
          value={retailerId}
          onChange={resetPage(setRetailerId)}
          allLabel="All retailers"
          className="w-52 bg-card"
          options={(retailers.rows ?? []).map((r) => ({ value: r.id, label: r.name }))}
        />
        <div className="flex flex-col gap-1">
          <Label htmlFor="from" className="text-xs text-muted-foreground">
            From
          </Label>
          <Input id="from" type="date" value={from} onChange={(e) => resetPage(setFrom)(e.target.value)} className="w-40 bg-card" />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor="to" className="text-xs text-muted-foreground">
            To
          </Label>
          <Input id="to" type="date" value={to} onChange={(e) => resetPage(setTo)(e.target.value)} className="w-40 bg-card" aria-invalid={dateError ? true : undefined} />
        </div>
      </FilterBar>
      {dateError ? (
        <p role="alert" className="text-sm text-destructive">
          {dateError}
        </p>
      ) : null}

      <Panel>
        <DataTable
          caption="Orders"
          rows={rows}
          rowKey={(r) => r.id}
          loading={list.isLoading}
          error={list.error}
          onRetry={() => list.refetch()}
          onRowClick={(r) => setSelected(r.id)}
          selectedKey={selectedId}
          empty={
            <EmptyState
              icon={ShoppingCartIcon}
              title={anyFilter ? "No orders match these filters" : "No orders yet"}
              description={
                search && list.data?.hasMore
                  ? "Search only covers this page. Try the next page or narrow the filters."
                  : anyFilter
                    ? "Try a different status, retailer or date range."
                    : "Orders created here or received on WhatsApp will appear in this list."
              }
            />
          }
          columns={[
            {
              key: "no",
              header: "Order",
              cell: (r) => (
                <span className="flex items-center gap-1.5 font-medium">
                  {ATTENTION.includes(r.status) ? <span className="size-1.5 rounded-full bg-primary" aria-label="Needs attention" /> : null}
                  {r.order_number}
                </span>
              ),
            },
            {
              key: "retailer",
              header: "Retailer",
              cell: (r) => retailers.byId.get(r.retailer_id)?.name ?? <span className="text-muted-foreground">—</span>,
              className: "max-w-52 truncate",
            },
            { key: "status", header: "Status", cell: (r) => <StatusBadge status={r.status} /> },
            { key: "created", header: "Placed", cell: (r) => formatDateTime(r.created_at), hideBelow: "md" },
            { key: "notes", header: "Notes", cell: (r) => <span className="text-muted-foreground">{r.notes || "—"}</span>, hideBelow: "lg", className: "max-w-56 truncate" },
            { key: "total", header: "Total", align: "right", cell: (r) => formatINR(r.total_amount) },
          ]}
        />
        {!list.isLoading && !list.error ? (
          <Pager page={page} pageSize={PAGE_SIZE} hasMore={list.data?.hasMore ?? false} count={list.data?.rows.length ?? 0} onPage={setPage} disabled={list.isFetching} />
        ) : null}
      </Panel>

      <OrderDrawer orderId={selectedId} onClose={() => setSelected(null)} />
      <CreateOrderDialog
        open={createOpen}
        onOpenChange={(o) => {
          setCreateOpen(o)
          if (!o && params.get("new")) setSelected(selectedId)
        }}
        onCreated={(order) => setSelected(order.id)}
      />
    </div>
  )
}
