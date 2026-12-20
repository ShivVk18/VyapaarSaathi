"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { PencilIcon, PlusIcon, StoreIcon } from "lucide-react"
import Link from "next/link"
import { usePathname, useRouter, useSearchParams } from "next/navigation"
import { useMemo, useState } from "react"
import { toast } from "sonner"

import { ConfirmDialog } from "@/components/common/confirm-dialog"
import { DataTable, Pager, paginate } from "@/components/common/data-table"
import { EmptyState } from "@/components/common/empty-state"
import { ErrorState } from "@/components/common/error-state"
import { FilterBar, FilterSelect } from "@/components/common/filter-bar"
import { TableSkeleton } from "@/components/common/loading-skeleton"
import { PageHeader } from "@/components/common/page-header"
import { KeyValue, Panel } from "@/components/common/panel"
import { SearchInput } from "@/components/common/search-input"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { useDebounced } from "@/hooks/use-debounced"
import { useRetailers } from "@/hooks/use-lookups"
import { qk } from "@/lib/api/keys"
import { ordersApi } from "@/lib/api/orders"
import { retailersApi } from "@/lib/api/retailers"
import type { Retailer } from "@/lib/api/types"
import { formatDate, formatDateTime, formatINR } from "@/lib/format"

import { RetailerFormDialog } from "./retailer-form"
import { RetailerPrices } from "./retailer-prices"

const PAGE_SIZE = 25
const LANG: Record<string, string> = { EN: "English", HI: "Hindi", HINGLISH: "Hinglish" }

export function RetailersClient() {
  const router = useRouter()
  const pathname = usePathname()
  const params = useSearchParams()
  const can = useCan()
  const retailers = useRetailers()

  const [search, setSearch] = useState("")
  const [state, setState] = useState("active")
  const [page, setPage] = useState(0)
  const [formOpen, setFormOpen] = useState(params.get("new") === "1")
  const [editing, setEditing] = useState<Retailer | null>(null)
  const selectedId = params.get("id")
  const q = useDebounced(search)

  const setSelected = (id: string | null) => {
    const next = new URLSearchParams(params.toString())
    next.delete("new")
    if (id) next.set("id", id)
    else next.delete("id")
    const qs = next.toString()
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false })
  }

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const digits = needle.replace(/\D/g, "")
    return (retailers.rows ?? []).filter((r) => {
      if (state === "active" && !r.is_active) return false
      if (state === "inactive" && r.is_active) return false
      if (!needle) return true
      return r.name.toLowerCase().includes(needle) || (digits.length >= 3 && r.phone.includes(digits))
    })
  }, [retailers.rows, q, state])
  const pageData = paginate(filtered, page, PAGE_SIZE)

  return (
    <div className="space-y-4">
      <PageHeader
        title="Retailers"
        description="Shops that order from you on WhatsApp."
        actions={
          can(PERM.retailersWrite) ? (
            <Button
              onClick={() => {
                setEditing(null)
                setFormOpen(true)
              }}
            >
              <PlusIcon /> Add retailer
            </Button>
          ) : null
        }
      />
      <FilterBar
        canReset={!!search || state !== "active"}
        onReset={() => {
          setSearch("")
          setState("active")
          setPage(0)
        }}
      >
        <SearchInput
          label="Search retailers by name or phone"
          placeholder="Name or phone"
          value={search}
          onChange={(v) => {
            setSearch(v)
            setPage(0)
          }}
          className="sm:w-72"
        />
        <FilterSelect
          label="Status"
          value={state}
          onChange={(v) => {
            setState(v)
            setPage(0)
          }}
          allLabel="All retailers"
          options={[
            { value: "active", label: "Active" },
            { value: "inactive", label: "Inactive" },
          ]}
        />
      </FilterBar>
      {retailers.truncated ? (
        <p className="text-xs text-warning">Showing the first 5,000 retailers. Search covers only those.</p>
      ) : null}

      <Panel>
        <DataTable
          caption="Retailers"
          rows={pageData.rows}
          rowKey={(r) => r.id}
          loading={retailers.isLoading}
          error={retailers.error}
          onRetry={() => retailers.refetch()}
          onRowClick={(r) => setSelected(r.id)}
          selectedKey={selectedId}
          empty={
            <EmptyState
              icon={StoreIcon}
              title={search || state !== "active" ? "No retailers match" : "No retailers yet"}
              description={search ? "Check the spelling or search by the last digits of the phone number." : "Add your first retailer to start taking orders."}
            />
          }
          columns={[
            { key: "name", header: "Retailer", cell: (r) => <span className="font-medium">{r.name}</span>, className: "max-w-56 truncate" },
            { key: "phone", header: "Phone", cell: (r) => <span className="tabular">{r.phone}</span> },
            { key: "address", header: "Address", cell: (r) => <span className="text-muted-foreground">{r.address || "—"}</span>, hideBelow: "lg", className: "max-w-64 truncate" },
            { key: "limit", header: "Credit limit", align: "right", cell: (r) => formatINR(r.credit_limit), hideBelow: "sm" },
            { key: "status", header: "Status", cell: (r) => <StatusBadge status={r.is_active ? "ACTIVE" : "INACTIVE"} label={r.is_active ? "Active" : "Inactive"} /> },
            { key: "since", header: "Added", cell: (r) => formatDate(r.created_at), hideBelow: "md" },
          ]}
        />
        {!retailers.isLoading && !retailers.error ? (
          <Pager page={page} pageSize={PAGE_SIZE} hasMore={pageData.hasMore} count={pageData.rows.length} onPage={setPage} />
        ) : null}
      </Panel>

      <RetailerDrawer
        retailerId={selectedId}
        onClose={() => setSelected(null)}
        onEdit={(r) => {
          setEditing(r)
          setFormOpen(true)
        }}
      />
      <RetailerFormDialog
        open={formOpen}
        onOpenChange={(o) => {
          setFormOpen(o)
          if (!o && params.get("new")) setSelected(selectedId)
        }}
        retailer={editing}
        onSaved={(r) => !editing && setSelected(r.id)}
      />
    </div>
  )
}

function RetailerDrawer({ retailerId, onClose, onEdit }: { retailerId: string | null; onClose: () => void; onEdit: (r: Retailer) => void }) {
  const can = useCan()
  const qc = useQueryClient()
  const [confirmDeactivate, setConfirmDeactivate] = useState(false)
  const enabled = !!retailerId

  const retailer = useQuery({ queryKey: qk.retailer(retailerId ?? ""), queryFn: () => retailersApi.get(retailerId!), enabled })
  const balance = useQuery({
    queryKey: [...qk.credit, "balance", retailerId],
    queryFn: () => retailersApi.balance(retailerId!),
    enabled: enabled && can(PERM.creditRead),
  })
  const orders = useQuery({
    queryKey: qk.ordersList({ retailer: retailerId, recent: 10 }),
    queryFn: () => ordersApi.recent(10, { retailer_id: retailerId! }),
    enabled,
  })

  const deactivate = useMutation({
    mutationFn: () => retailersApi.deactivate(retailerId!),
    onSuccess: () => {
      toast.success("Retailer deactivated.")
      setConfirmDeactivate(false)
      qc.invalidateQueries({ queryKey: qk.retailers })
    },
  })

  const r = retailer.data
  return (
    <Sheet open={enabled} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full gap-0 overflow-y-auto sm:max-w-lg">
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2">
            {r?.name ?? "Retailer"}
            {r ? <StatusBadge status={r.is_active ? "ACTIVE" : "INACTIVE"} label={r.is_active ? "Active" : "Inactive"} /> : null}
          </SheetTitle>
          <SheetDescription>{r ? `${r.phone} · since ${formatDate(r.created_at)}` : "Loading…"}</SheetDescription>
        </SheetHeader>
        {retailer.isLoading ? (
          <TableSkeleton rows={5} columns={2} />
        ) : retailer.error ? (
          <ErrorState error={retailer.error} onRetry={() => retailer.refetch()} />
        ) : r ? (
          <div className="space-y-5 p-4">
            <section>
              <h3 className="mb-2 text-sm font-semibold">Credit</h3>
              {!can(PERM.creditRead) ? (
                <p className="rounded-md border px-3 py-2 text-sm text-muted-foreground">
                  Credit limit {formatINR(r.credit_limit)}. Balances are visible to the owner only.
                </p>
              ) : balance.isLoading ? (
                <TableSkeleton rows={3} columns={2} />
              ) : balance.error ? (
                <ErrorState error={balance.error} onRetry={() => balance.refetch()} />
              ) : balance.data ? (
                <dl className="divide-y rounded-md border px-3">
                  <KeyValue label="Outstanding balance">
                    <span className={Number(balance.data.available_credit) < 0 ? "text-destructive" : undefined}>
                      {formatINR(balance.data.outstanding_balance)}
                    </span>
                  </KeyValue>
                  <KeyValue label="Credit limit">{formatINR(balance.data.credit_limit)}</KeyValue>
                  <KeyValue label="Available credit">{formatINR(balance.data.available_credit)}</KeyValue>
                </dl>
              ) : null}
              {can(PERM.creditRead) ? (
                <Button variant="link" size="sm" className="mt-1 px-0" asChild>
                  <Link href={`/dashboard/credit?retailer=${r.id}`}>Open ledger</Link>
                </Button>
              ) : null}
            </section>

            <dl className="divide-y rounded-md border px-3">
              <KeyValue label="Address">{r.address || "—"}</KeyValue>
              <KeyValue label="Message language">{r.preferred_language ? LANG[r.preferred_language] : "Distributor default"}</KeyValue>
              <KeyValue label="Notifications">{r.notifications_opt_out ? "Opted out" : "On"}</KeyValue>
            </dl>

            <RetailerPrices retailerId={r.id} editable={can(PERM.pricingWrite) && r.is_active} />

            <section>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-sm font-semibold">Recent orders</h3>
                <Button variant="link" size="sm" className="px-0" asChild>
                  <Link href={`/dashboard/orders?retailer=${r.id}`}>All orders</Link>
                </Button>
              </div>
              {orders.isLoading ? (
                <TableSkeleton rows={4} columns={3} />
              ) : orders.error ? (
                <ErrorState error={orders.error} onRetry={() => orders.refetch()} />
              ) : !orders.data?.length ? (
                <p className="rounded-md border border-dashed p-4 text-center text-sm text-muted-foreground">No orders from this retailer yet.</p>
              ) : (
                <ul className="divide-y rounded-md border">
                  {orders.data.map((o) => (
                    <li key={o.id}>
                      <Link href={`/dashboard/orders?id=${o.id}`} className="flex items-center justify-between gap-3 px-3 py-2 text-sm hover:bg-muted/50">
                        <span className="font-medium">{o.order_number}</span>
                        <span className="hidden text-xs text-muted-foreground sm:inline">{formatDateTime(o.created_at)}</span>
                        <StatusBadge status={o.status} />
                        <span className="tabular w-24 text-right">{formatINR(o.total_amount)}</span>
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <div className="flex flex-wrap gap-2 border-t pt-4">
              {can(PERM.retailersWrite) ? (
                <Button variant="outline" onClick={() => onEdit(r)}>
                  <PencilIcon /> Edit
                </Button>
              ) : null}
              {r.is_active && can(PERM.retailersDelete) ? (
                <Button variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setConfirmDeactivate(true)}>
                  Deactivate
                </Button>
              ) : null}
              {!r.is_active ? (
                <p className="text-sm text-muted-foreground">Inactive retailers can’t place orders. Reactivation isn’t available in the API yet.</p>
              ) : null}
            </div>
          </div>
        ) : null}
        <ConfirmDialog
          open={confirmDeactivate}
          onOpenChange={setConfirmDeactivate}
          title={`Deactivate ${r?.name ?? "retailer"}?`}
          description="They won’t be able to place new orders. Order history and credit records are kept."
          confirmLabel="Deactivate"
          destructive
          pending={deactivate.isPending}
          onConfirm={() => deactivate.mutate()}
        />
      </SheetContent>
    </Sheet>
  )
}

