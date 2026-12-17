"use client"

import { useQuery } from "@tanstack/react-query"
import { BoxesIcon, MoreHorizontalIcon } from "lucide-react"
import Link from "next/link"
import { useSearchParams } from "next/navigation"
import { useMemo, useState } from "react"

import { DataTable, Pager, paginate } from "@/components/common/data-table"
import { EmptyState } from "@/components/common/empty-state"
import { FilterBar, FilterSelect } from "@/components/common/filter-bar"
import { PageHeader } from "@/components/common/page-header"
import { Panel } from "@/components/common/panel"
import { SearchInput } from "@/components/common/search-input"
import { StatCard } from "@/components/common/stat-card"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { useDebounced } from "@/hooks/use-debounced"
import { useCategories, useProducts } from "@/hooks/use-lookups"
import { analyticsApi } from "@/lib/api/analytics"
import { inventoryApi } from "@/lib/api/inventory"
import { qk } from "@/lib/api/keys"
import type { Inventory, Product } from "@/lib/api/types"
import { formatQty } from "@/lib/format"

import { AdjustStockDialog, MovementsDrawer, ThresholdDialog, TrackStockDialog } from "./inventory-dialogs"

const PAGE_SIZE = 30
type StockState = "OUT_OF_STOCK" | "LOW_STOCK" | "IN_STOCK" | "NOT_TRACKED"
type Row = { product: Product; inv?: Inventory; state: StockState; threshold: string | null; thresholdIsDefault: boolean }

export function InventoryClient() {
  const params = useSearchParams()
  const can = useCan()
  const products = useProducts()
  const categories = useCategories()
  const stock = useQuery({ queryKey: qk.inventory, queryFn: ({ signal }) => inventoryApi.all(signal) })
  const analytics = useQuery({ queryKey: qk.analytics("inventory", { top: 50 }), queryFn: () => analyticsApi.inventory({ top: 50 }) })

  const [search, setSearch] = useState("")
  const [state, setState] = useState("")
  const [category, setCategory] = useState("")
  const [page, setPage] = useState(0)
  const [adjusting, setAdjusting] = useState<Row | null>(null)
  const [thresholdFor, setThresholdFor] = useState<Row | null>(null)
  const [tracking, setTracking] = useState<Product | null>(null)
  const [history, setHistory] = useState<Product | null>(null)
  const q = useDebounced(search)
  const focus = params.get("product")

  // The backend's default threshold, as reported on analytics rows that use it.
  const defaultThreshold = useMemo(() => {
    const a = analytics.data
    const row = [...(a?.low_stock.products ?? []), ...(a?.out_of_stock.products ?? []), ...(a?.slow_moving.products ?? [])].find((p) => p.threshold_is_default)
    return row?.low_stock_threshold ?? null
  }, [analytics.data])
  const flaggedLow = useMemo(() => new Set((analytics.data?.low_stock.products ?? []).map((p) => p.product_id)), [analytics.data])

  const rows = useMemo<Row[]>(() => {
    const byProduct = new Map((stock.data?.rows ?? []).map((i) => [i.product_id, i]))
    return (products.rows ?? [])
      .filter((p) => p.is_active)
      .map((product) => {
        const inv = byProduct.get(product.id)
        const threshold = inv?.low_stock_threshold ?? defaultThreshold
        let s: StockState = "NOT_TRACKED"
        if (inv) {
          // Same rule as the backend: out when available <= 0, low when 0 < available <= threshold.
          const avail = Number(inv.available_quantity)
          if (avail <= 0) s = "OUT_OF_STOCK"
          else if (flaggedLow.has(product.id) || (threshold !== null && avail <= Number(threshold))) s = "LOW_STOCK"
          else s = "IN_STOCK"
        }
        return { product, inv, state: s, threshold, thresholdIsDefault: !inv?.low_stock_threshold }
      })
  }, [products.rows, stock.data, defaultThreshold, flaggedLow])

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    const order: Record<StockState, number> = { OUT_OF_STOCK: 0, LOW_STOCK: 1, IN_STOCK: 2, NOT_TRACKED: 3 }
    return rows
      .filter((r) => (focus ? r.product.id === focus : true))
      .filter((r) => !state || r.state === state)
      .filter((r) => !category || r.product.category_id === category)
      .filter((r) => !needle || r.product.name.toLowerCase().includes(needle) || r.product.sku.toLowerCase().includes(needle))
      .sort((a, b) => order[a.state] - order[b.state] || a.product.name.localeCompare(b.product.name))
  }, [rows, q, state, category, focus])
  const pageData = paginate(filtered, page, PAGE_SIZE)
  const a = analytics.data
  const loading = products.isLoading || stock.isLoading
  const canWrite = can(PERM.inventoryWrite)

  return (
    <div className="space-y-4">
      <PageHeader title="Inventory" description="Available stock can be promised to new orders; reserved stock is held for confirmed orders." />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Active products" value={a?.active_products ?? "—"} loading={analytics.isLoading} />
        <StatCard label="Out of stock" value={a?.out_of_stock.count ?? "—"} loading={analytics.isLoading} tone={a && a.out_of_stock.count > 0 ? "danger" : "default"} />
        <StatCard label="Low stock" value={a?.low_stock.count ?? "—"} loading={analytics.isLoading} tone={a && a.low_stock.count > 0 ? "warning" : "default"} />
        <StatCard
          label="Default alert level"
          value={defaultThreshold !== null ? formatQty(defaultThreshold) : "—"}
          hint={defaultThreshold !== null ? "Used where no product threshold is set" : "Reported once a product at the default level is flagged"}
          loading={analytics.isLoading}
        />
      </div>

      <FilterBar
        canReset={!!search || !!state || !!category}
        onReset={() => {
          setSearch("")
          setState("")
          setCategory("")
          setPage(0)
        }}
      >
        <SearchInput label="Search stock by product name or SKU" placeholder="Product or SKU" value={search} onChange={(v) => (setSearch(v), setPage(0))} className="sm:w-72" />
        <FilterSelect
          label="Stock level"
          value={state}
          onChange={(v) => (setState(v), setPage(0))}
          allLabel="All levels"
          options={[
            { value: "OUT_OF_STOCK", label: "Out of stock" },
            { value: "LOW_STOCK", label: "Low stock" },
            { value: "IN_STOCK", label: "In stock" },
            { value: "NOT_TRACKED", label: "Not tracked" },
          ]}
        />
        <FilterSelect label="Category" value={category} onChange={(v) => (setCategory(v), setPage(0))} allLabel="All categories" options={(categories.rows ?? []).map((c) => ({ value: c.id, label: c.name }))} />
      </FilterBar>
      {focus ? (
        <p className="text-sm text-muted-foreground">
          Showing one product.{" "}
          <Link href="/dashboard/inventory" className="text-primary hover:underline">
            Show all
          </Link>
        </p>
      ) : null}

      <Panel>
        <DataTable
          caption="Inventory"
          rows={pageData.rows}
          rowKey={(r) => r.product.id}
          loading={loading}
          error={products.error ?? stock.error}
          onRetry={() => {
            products.refetch()
            stock.refetch()
          }}
          empty={<EmptyState icon={BoxesIcon} title={rows.length ? "No products match" : "No active products"} description={rows.length ? undefined : "Add products to your catalog first."} />}
          columns={[
            {
              key: "name",
              header: "Product",
              cell: (r) => (
                <div className="min-w-0">
                  <p className="truncate font-medium">{r.product.name}</p>
                  <p className="font-mono text-[11px] text-muted-foreground">{r.product.sku}</p>
                </div>
              ),
              className: "max-w-64",
            },
            { key: "state", header: "Level", cell: (r) => <StatusBadge status={r.state} /> },
            { key: "avail", header: "Available", align: "right", cell: (r) => (r.inv ? `${formatQty(r.inv.available_quantity)} ${r.product.unit}` : "—") },
            { key: "res", header: "Reserved", align: "right", cell: (r) => (r.inv ? formatQty(r.inv.reserved_quantity) : "—"), hideBelow: "sm" },
            {
              key: "th",
              header: "Alert at",
              align: "right",
              hideBelow: "md",
              cell: (r) => (r.inv ? (r.threshold !== null ? <span title={r.thresholdIsDefault ? "Default threshold" : "Product threshold"}>{formatQty(r.threshold)}{r.thresholdIsDefault ? <span className="text-muted-foreground"> (default)</span> : null}</span> : "Default") : "—"),
            },
            {
              key: "actions",
              header: <span className="sr-only">Actions</span>,
              align: "right",
              cell: (r) => (
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="ghost" size="icon-sm" aria-label={`Actions for ${r.product.name}`}>
                      <MoreHorizontalIcon />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {r.inv ? <DropdownMenuItem onSelect={() => setHistory(r.product)}>Stock history</DropdownMenuItem> : null}
                    {r.inv && canWrite ? <DropdownMenuItem onSelect={() => setAdjusting(r)}>Adjust stock</DropdownMenuItem> : null}
                    {r.inv && canWrite ? <DropdownMenuItem onSelect={() => setThresholdFor(r)}>Set alert level</DropdownMenuItem> : null}
                    {!r.inv && canWrite ? <DropdownMenuItem onSelect={() => setTracking(r.product)}>Start tracking stock</DropdownMenuItem> : null}
                    {!r.inv && !canWrite ? <DropdownMenuItem disabled>Not tracked</DropdownMenuItem> : null}
                  </DropdownMenuContent>
                </DropdownMenu>
              ),
            },
          ]}
        />
        {!loading ? <Pager page={page} pageSize={PAGE_SIZE} hasMore={pageData.hasMore} count={pageData.rows.length} onPage={setPage} /> : null}
      </Panel>
      {!canWrite ? <p className="text-xs text-muted-foreground">Stock changes are limited to the owner. You can view levels and history.</p> : null}

      <AdjustStockDialog item={adjusting?.inv ?? null} product={adjusting?.product} onOpenChange={(o) => !o && setAdjusting(null)} />
      <ThresholdDialog item={thresholdFor?.inv ?? null} product={thresholdFor?.product} onOpenChange={(o) => !o && setThresholdFor(null)} />
      <TrackStockDialog product={tracking} onOpenChange={(o) => !o && setTracking(null)} />
      <MovementsDrawer product={history} onClose={() => setHistory(null)} />
    </div>
  )
}
