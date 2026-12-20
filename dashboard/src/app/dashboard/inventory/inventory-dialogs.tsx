"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Controller, useForm, useWatch } from "react-hook-form"
import { toast } from "sonner"
import { useEffect } from "react"
import { z } from "zod"

import { ErrorState } from "@/components/common/error-state"
import { Field, fieldA11y, FormDialog } from "@/components/common/form-dialog"
import { TableSkeleton } from "@/components/common/loading-skeleton"
import { StatusBadge } from "@/components/common/status-badge"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { getAll } from "@/lib/api/client"
import { inventoryApi } from "@/lib/api/inventory"
import { qk } from "@/lib/api/keys"
import type { Inventory, Product, StockMovement } from "@/lib/api/types"
import { formatDateTime, formatQty } from "@/lib/format"
import { quantity } from "@/lib/validation"

const invalidateStock = (qc: ReturnType<typeof useQueryClient>) => {
  qc.invalidateQueries({ queryKey: qk.inventory })
  qc.invalidateQueries({ queryKey: qk.onboarding })
  qc.invalidateQueries({ queryKey: ["analytics"] })
}

const adjustSchema = z
  .object({
    movement_type: z.enum(["STOCK_IN", "ADJUSTMENT"]),
    quantity_delta: quantity("Quantity", { allowNegative: true }),
    reason: z.string().trim().min(3, "Give a short reason (at least 3 characters)").max(255),
  })
  .refine((v) => Number(v.quantity_delta) !== 0, { path: ["quantity_delta"], message: "Quantity can’t be zero" })
  .refine((v) => v.movement_type !== "STOCK_IN" || !v.quantity_delta.startsWith("-"), {
    path: ["quantity_delta"],
    message: "Stock received must be a positive quantity",
  })
type AdjustValues = z.infer<typeof adjustSchema>

/** Sends a delta to the server, which applies it and records a stock movement. */
export function AdjustStockDialog({ item, product, onOpenChange }: { item: Inventory | null; product?: Product; onOpenChange: (o: boolean) => void }) {
  const qc = useQueryClient()
  const form = useForm<AdjustValues>({ resolver: zodResolver(adjustSchema), defaultValues: { movement_type: "STOCK_IN", quantity_delta: "", reason: "" } })
  useEffect(() => {
    if (item) form.reset({ movement_type: "STOCK_IN", quantity_delta: "", reason: "" })
  }, [item, form])
  const type = useWatch({ control: form.control, name: "movement_type" })

  const adjust = useMutation({
    mutationFn: (v: AdjustValues) => inventoryApi.adjust(item!.id, v),
    onSuccess: (inv) => {
      toast.success(`Stock updated. Available now ${formatQty(inv.available_quantity)} ${product?.unit ?? ""}.`)
      invalidateStock(qc)
      onOpenChange(false)
    },
  })
  const e = form.formState.errors

  return (
    <FormDialog
      open={!!item}
      onOpenChange={onOpenChange}
      title={`Adjust stock · ${product?.name ?? ""}`}
      description={item ? `Currently ${formatQty(item.available_quantity)} available, ${formatQty(item.reserved_quantity)} reserved.` : undefined}
      submitLabel="Record adjustment"
      pending={adjust.isPending}
      onSubmit={form.handleSubmit((v) => adjust.mutate(v))}
    >
      <Field id="adj-type" label="Type">
        <Controller
          control={form.control}
          name="movement_type"
          render={({ field }) => (
            <Select value={field.value} onValueChange={field.onChange}>
              <SelectTrigger id="adj-type" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="STOCK_IN">Stock received (add)</SelectItem>
                <SelectItem value="ADJUSTMENT">Correction (add or remove)</SelectItem>
              </SelectContent>
            </Select>
          )}
        />
      </Field>
      <Field
        id="adj-qty"
        label={`Quantity${product ? ` (${product.unit})` : ""}`}
        error={e.quantity_delta?.message}
        hint={type === "ADJUSTMENT" ? "Use a negative number to remove stock, e.g. -5 for damaged goods." : "Quantity received."}
      >
        <Input {...fieldA11y("adj-qty", e.quantity_delta?.message)} inputMode="decimal" {...form.register("quantity_delta")} />
      </Field>
      <Field id="adj-reason" label="Reason" error={e.reason?.message}>
        <Input {...fieldA11y("adj-reason", e.reason?.message)} placeholder="e.g. Delivery from HUL, invoice 4471" {...form.register("reason")} />
      </Field>
    </FormDialog>
  )
}

const thresholdSchema = z.object({ threshold: z.union([z.literal(""), quantity("Threshold")]) })

export function ThresholdDialog({ item, product, onOpenChange }: { item: Inventory | null; product?: Product; onOpenChange: (o: boolean) => void }) {
  const qc = useQueryClient()
  const form = useForm<z.infer<typeof thresholdSchema>>({ resolver: zodResolver(thresholdSchema), defaultValues: { threshold: "" } })
  useEffect(() => {
    if (item) form.reset({ threshold: item.low_stock_threshold ? String(Number(item.low_stock_threshold)) : "" })
  }, [item, form])
  const save = useMutation({
    mutationFn: (v: { threshold: string }) => inventoryApi.setThreshold(item!.id, v.threshold === "" ? null : v.threshold),
    onSuccess: () => {
      toast.success("Low-stock threshold saved.")
      invalidateStock(qc)
      onOpenChange(false)
    },
  })
  const e = form.formState.errors
  return (
    <FormDialog
      open={!!item}
      onOpenChange={onOpenChange}
      title={`Low-stock alert · ${product?.name ?? ""}`}
      submitLabel="Save threshold"
      pending={save.isPending}
      onSubmit={form.handleSubmit((v) => save.mutate(v))}
    >
      <Field id="th" label={`Alert when available is at or below${product ? ` (${product.unit})` : ""}`} error={e.threshold?.message} hint="Leave empty to use the distributor-wide default.">
        <Input {...fieldA11y("th", e.threshold?.message)} inputMode="decimal" {...form.register("threshold")} />
      </Field>
    </FormDialog>
  )
}

const trackSchema = z.object({ available_quantity: quantity("Opening stock") })

export function TrackStockDialog({ product, onOpenChange }: { product: Product | null; onOpenChange: (o: boolean) => void }) {
  const qc = useQueryClient()
  const form = useForm<z.infer<typeof trackSchema>>({ resolver: zodResolver(trackSchema), defaultValues: { available_quantity: "0" } })
  const create = useMutation({
    mutationFn: (v: { available_quantity: string }) => inventoryApi.create({ product_id: product!.id, available_quantity: v.available_quantity }),
    onSuccess: () => {
      toast.success("Stock tracking started.")
      invalidateStock(qc)
      form.reset({ available_quantity: "0" })
      onOpenChange(false)
    },
  })
  const e = form.formState.errors
  return (
    <FormDialog
      open={!!product}
      onOpenChange={onOpenChange}
      title={`Track stock · ${product?.name ?? ""}`}
      description="Orders for untracked products can’t reserve stock."
      submitLabel="Start tracking"
      pending={create.isPending}
      onSubmit={form.handleSubmit((v) => create.mutate(v))}
    >
      <Field id="open" label={`Opening stock${product ? ` (${product.unit})` : ""}`} error={e.available_quantity?.message}>
        <Input {...fieldA11y("open", e.available_quantity?.message)} inputMode="decimal" {...form.register("available_quantity")} />
      </Field>
    </FormDialog>
  )
}

export function MovementsDrawer({ product, onClose }: { product: Product | null; onClose: () => void }) {
  const q = useQuery({
    queryKey: qk.movements({ product: product?.id }),
    // The API lists oldest first; load this product's history and show newest first.
    queryFn: async ({ signal }) => {
      const res = await getAll<StockMovement>("/stock-movements/", { product_id: product!.id }, signal, 100, 2000)
      return { rows: [...res.rows].reverse(), truncated: res.truncated }
    },
    enabled: !!product,
  })
  return (
    <Sheet open={!!product} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full gap-0 overflow-y-auto sm:max-w-lg">
        <SheetHeader className="border-b">
          <SheetTitle>Stock history</SheetTitle>
          <SheetDescription>
            {product?.name} · {product?.sku}
          </SheetDescription>
        </SheetHeader>
        {q.isLoading ? (
          <TableSkeleton rows={6} columns={3} />
        ) : q.error ? (
          <ErrorState error={q.error} onRetry={() => q.refetch()} />
        ) : !q.data?.rows.length ? (
          <p className="p-6 text-center text-sm text-muted-foreground">No stock movements recorded yet.</p>
        ) : (
          <>
            {q.data.truncated ? <p className="px-4 pt-3 text-xs text-warning">Showing the most recent part of a long history (first 2,000 movements loaded).</p> : null}
            <ul className="divide-y">
              {q.data.rows.map((m) => (
                <li key={m.id} className="flex items-start justify-between gap-3 px-4 py-2.5 text-sm">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <StatusBadge status={m.movement_type} />
                      <span className="tabular font-medium">
                        {formatQty(m.quantity)} {product?.unit}
                      </span>
                    </div>
                    <p className="mt-0.5 truncate text-xs text-muted-foreground" title={m.reason}>
                      {m.reason}
                    </p>
                  </div>
                  <span className="shrink-0 text-xs text-muted-foreground">{formatDateTime(m.created_at)}</span>
                </li>
              ))}
            </ul>
          </>
        )}
      </SheetContent>
    </Sheet>
  )
}
