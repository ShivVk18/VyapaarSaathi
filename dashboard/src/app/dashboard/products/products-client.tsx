"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { FolderTreeIcon, PackageIcon, PencilIcon, PlusIcon } from "lucide-react"
import Link from "next/link"
import { usePathname, useRouter, useSearchParams } from "next/navigation"
import { useMemo, useState } from "react"
import { toast } from "sonner"

import { ConfirmDialog } from "@/components/common/confirm-dialog"
import { DataTable, Pager, paginate } from "@/components/common/data-table"
import { EmptyState } from "@/components/common/empty-state"
import { FilterBar, FilterSelect } from "@/components/common/filter-bar"
import { PageHeader } from "@/components/common/page-header"
import { KeyValue, Panel } from "@/components/common/panel"
import { SearchInput } from "@/components/common/search-input"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { useDebounced } from "@/hooks/use-debounced"
import { useCategories, useProducts } from "@/hooks/use-lookups"
import { inventoryApi } from "@/lib/api/inventory"
import { qk } from "@/lib/api/keys"
import { productsApi } from "@/lib/api/products"
import type { Product } from "@/lib/api/types"
import { formatDateTime, formatINR, formatQty } from "@/lib/format"

import { CategoriesDialog, ProductFormDialog } from "./product-forms"

const PAGE_SIZE = 25

export function ProductsClient() {
  const router = useRouter()
  const pathname = usePathname()
  const params = useSearchParams()
  const can = useCan()
  const products = useProducts()
  const categories = useCategories()

  const [search, setSearch] = useState("")
  const [category, setCategory] = useState("")
  const [state, setState] = useState("active")
  const [page, setPage] = useState(0)
  const [formOpen, setFormOpen] = useState(params.get("new") === "1")
  const [editing, setEditing] = useState<Product | null>(null)
  const [catsOpen, setCatsOpen] = useState(false)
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
    return (products.rows ?? []).filter((p) => {
      if (state === "active" && !p.is_active) return false
      if (state === "inactive" && p.is_active) return false
      if (category && p.category_id !== category) return false
      return !needle || p.name.toLowerCase().includes(needle) || p.sku.toLowerCase().includes(needle) || (p.brand?.toLowerCase().includes(needle) ?? false)
    })
  }, [products.rows, q, state, category])
  const pageData = paginate(filtered, page, PAGE_SIZE)
  const reset = (fn: (v: string) => void) => (v: string) => {
    fn(v)
    setPage(0)
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="Products"
        description="Your catalog. Retailers’ WhatsApp orders are matched against these products."
        actions={
          can(PERM.catalogWrite) ? (
            <>
              <Button variant="outline" onClick={() => setCatsOpen(true)}>
                <FolderTreeIcon /> Manage categories
              </Button>
              <Button
                onClick={() => {
                  setEditing(null)
                  setFormOpen(true)
                }}
              >
                <PlusIcon /> Add product
              </Button>
            </>
          ) : null
        }
      />
      <FilterBar
        canReset={!!search || !!category || state !== "active"}
        onReset={() => {
          setSearch("")
          setCategory("")
          setState("active")
          setPage(0)
        }}
      >
        <SearchInput label="Search products by name, SKU or brand" placeholder="Name, SKU or brand" value={search} onChange={reset(setSearch)} className="sm:w-72" />
        <FilterSelect label="Category" value={category} onChange={reset(setCategory)} allLabel="All categories" options={(categories.rows ?? []).map((c) => ({ value: c.id, label: c.name }))} />
        <FilterSelect
          label="Status"
          value={state}
          onChange={reset(setState)}
          allLabel="All products"
          options={[
            { value: "active", label: "Active" },
            { value: "inactive", label: "Inactive" },
          ]}
        />
      </FilterBar>

      <Panel>
        <DataTable
          caption="Products"
          rows={pageData.rows}
          rowKey={(r) => r.id}
          loading={products.isLoading}
          error={products.error}
          onRetry={() => products.refetch()}
          onRowClick={(r) => setSelected(r.id)}
          selectedKey={selectedId}
          empty={
            <EmptyState
              icon={PackageIcon}
              title={search || category || state !== "active" ? "No products match" : "Your catalog is empty"}
              description={search ? "Try the SKU or a shorter name." : "Add products so incoming orders can be matched."}
            />
          }
          columns={[
            { key: "name", header: "Product", cell: (r) => <span className="font-medium">{r.name}</span>, className: "max-w-64 truncate" },
            { key: "sku", header: "SKU", cell: (r) => <span className="font-mono text-xs">{r.sku}</span> },
            { key: "cat", header: "Category", cell: (r) => categories.byId.get(r.category_id)?.name ?? "—", hideBelow: "md" },
            { key: "brand", header: "Brand", cell: (r) => r.brand || "—", hideBelow: "lg" },
            { key: "unit", header: "Unit", cell: (r) => r.unit, hideBelow: "sm" },
            { key: "price", header: "Base price", align: "right", cell: (r) => formatINR(r.base_price) },
            { key: "status", header: "Status", cell: (r) => <StatusBadge status={r.is_active ? "ACTIVE" : "INACTIVE"} label={r.is_active ? "Active" : "Inactive"} />, hideBelow: "sm" },
          ]}
        />
        {!products.isLoading && !products.error ? <Pager page={page} pageSize={PAGE_SIZE} hasMore={pageData.hasMore} count={pageData.rows.length} onPage={setPage} /> : null}
      </Panel>

      <ProductDrawer
        product={selectedId ? (products.byId.get(selectedId) ?? null) : null}
        open={!!selectedId}
        loading={products.isLoading}
        categoryName={(id) => categories.byId.get(id)?.name ?? "—"}
        onClose={() => setSelected(null)}
        onEdit={(p) => {
          setEditing(p)
          setFormOpen(true)
        }}
      />
      <ProductFormDialog
        open={formOpen}
        onOpenChange={(o) => {
          setFormOpen(o)
          if (!o && params.get("new")) setSelected(selectedId)
        }}
        product={editing}
        onSaved={(p) => !editing && setSelected(p.id)}
      />
      <CategoriesDialog open={catsOpen} onOpenChange={setCatsOpen} />
    </div>
  )
}

function ProductDrawer({
  product,
  open,
  loading,
  categoryName,
  onClose,
  onEdit,
}: {
  product: Product | null
  open: boolean
  loading: boolean
  categoryName: (id: string) => string
  onClose: () => void
  onEdit: (p: Product) => void
}) {
  const can = useCan()
  const qc = useQueryClient()
  const [confirm, setConfirm] = useState(false)
  const stock = useQuery({ queryKey: qk.inventory, queryFn: ({ signal }) => inventoryApi.all(signal), enabled: open })
  const inv = product ? stock.data?.rows.find((i) => i.product_id === product.id) : undefined

  const deactivate = useMutation({
    mutationFn: () => productsApi.deactivate(product!.id),
    onSuccess: () => {
      toast.success("Product deactivated.")
      setConfirm(false)
      qc.invalidateQueries({ queryKey: qk.products })
    },
  })

  return (
    <Sheet open={open} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full gap-0 overflow-y-auto sm:max-w-md">
        <SheetHeader className="border-b">
          <SheetTitle>{product?.name ?? (loading ? "Loading…" : "Product not found")}</SheetTitle>
          <SheetDescription>{product ? `SKU ${product.sku}` : ""}</SheetDescription>
        </SheetHeader>
        {product ? (
          <div className="space-y-5 p-4">
            <dl className="divide-y rounded-md border px-3">
              <KeyValue label="Status">
                <StatusBadge status={product.is_active ? "ACTIVE" : "INACTIVE"} label={product.is_active ? "Active" : "Inactive"} />
              </KeyValue>
              <KeyValue label="Category">{categoryName(product.category_id)}</KeyValue>
              <KeyValue label="Brand">{product.brand || "—"}</KeyValue>
              <KeyValue label="Unit">{product.unit}</KeyValue>
              <KeyValue label="Base price">{formatINR(product.base_price)}</KeyValue>
              <KeyValue label="Updated">{formatDateTime(product.updated_at)}</KeyValue>
            </dl>
            <section>
              <h3 className="mb-2 text-sm font-semibold">Stock</h3>
              {stock.isLoading ? (
                <p className="text-sm text-muted-foreground">Loading stock…</p>
              ) : inv ? (
                <dl className="divide-y rounded-md border px-3">
                  <KeyValue label="Available">{`${formatQty(inv.available_quantity)} ${product.unit}`}</KeyValue>
                  <KeyValue label="Reserved for orders">{`${formatQty(inv.reserved_quantity)} ${product.unit}`}</KeyValue>
                </dl>
              ) : (
                <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">Stock isn’t tracked for this product yet.</p>
              )}
              <Button variant="link" size="sm" className="mt-1 px-0" asChild>
                <Link href={`/dashboard/inventory?product=${product.id}`}>Open in inventory</Link>
              </Button>
            </section>
            {can(PERM.catalogWrite) ? (
              <div className="flex gap-2 border-t pt-4">
                <Button variant="outline" onClick={() => onEdit(product)}>
                  <PencilIcon /> Edit
                </Button>
                {product.is_active ? (
                  <Button variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setConfirm(true)}>
                    Deactivate
                  </Button>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}
        <ConfirmDialog
          open={confirm}
          onOpenChange={setConfirm}
          title={`Deactivate ${product?.name}?`}
          description="It will no longer be matched in new orders. Past orders are unaffected."
          confirmLabel="Deactivate"
          destructive
          pending={deactivate.isPending}
          onConfirm={() => deactivate.mutate()}
        />
      </SheetContent>
    </Sheet>
  )
}
