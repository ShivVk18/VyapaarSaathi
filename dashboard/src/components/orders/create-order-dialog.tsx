"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { PlusIcon, Trash2Icon } from "lucide-react"
import { useFieldArray, useForm, Controller } from "react-hook-form"
import { toast } from "sonner"
import { z } from "zod"

import { Field, fieldA11y, FormDialog } from "@/components/common/form-dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import { useProducts, useRetailers } from "@/hooks/use-lookups"
import { qk } from "@/lib/api/keys"
import { ordersApi } from "@/lib/api/orders"
import type { OrderDetail } from "@/lib/api/types"
import { formatINR } from "@/lib/format"
import { quantity } from "@/lib/validation"

const schema = z.object({
  retailer_id: z.string().min(1, "Choose a retailer"),
  notes: z.string().max(500, "Keep notes under 500 characters").optional(),
  items: z
    .array(z.object({ product_id: z.string().min(1, "Choose a product"), quantity: quantity("Quantity") }))
    .min(1, "Add at least one item")
    .refine((items) => new Set(items.map((i) => i.product_id)).size === items.length, "Each product can appear only once"),
})
type Values = z.infer<typeof schema>

/**
 * Creates an order in RECEIVED status. Prices and totals are computed by the
 * server (retailer-specific pricing applies), so none are shown before saving.
 */
export function CreateOrderDialog({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onCreated?: (order: OrderDetail) => void
}) {
  const qc = useQueryClient()
  const retailers = useRetailers()
  const products = useProducts()
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: { retailer_id: "", notes: "", items: [{ product_id: "", quantity: "" }] },
  })
  const items = useFieldArray({ control: form.control, name: "items" })
  const errors = form.formState.errors

  const create = useMutation({
    mutationFn: (v: Values) =>
      ordersApi.create({
        retailer_id: v.retailer_id,
        notes: v.notes?.trim() || null,
        items: v.items.map((i) => ({ product_id: i.product_id, quantity: i.quantity })),
      }),
    onSuccess: (order) => {
      toast.success(`Order ${order.order_number} created · ${formatINR(order.total_amount)}`)
      qc.invalidateQueries({ queryKey: qk.orders })
      qc.invalidateQueries({ queryKey: ["analytics"] })
      form.reset()
      onOpenChange(false)
      onCreated?.(order)
    },
  })

  const activeRetailers = (retailers.rows ?? []).filter((r) => r.is_active)
  const activeProducts = (products.rows ?? []).filter((p) => p.is_active)

  return (
    <FormDialog
      open={open}
      onOpenChange={(o) => {
        if (!o) form.reset()
        onOpenChange(o)
      }}
      wide
      title="Create order"
      description="The order is saved as Received. Confirm it afterwards to reserve stock and record credit."
      submitLabel="Create order"
      pending={create.isPending}
      onSubmit={form.handleSubmit((v) => create.mutate(v))}
    >
      <Field id="retailer_id" label="Retailer" error={errors.retailer_id?.message}>
        <Controller
          control={form.control}
          name="retailer_id"
          render={({ field }) => (
            <Select value={field.value} onValueChange={field.onChange} disabled={retailers.isLoading}>
              <SelectTrigger {...fieldA11y("retailer_id", errors.retailer_id?.message)} className="w-full">
                <SelectValue placeholder={retailers.isLoading ? "Loading retailers…" : "Select retailer"} />
              </SelectTrigger>
              <SelectContent>
                {activeRetailers.map((r) => (
                  <SelectItem key={r.id} value={r.id}>
                    {r.name} · {r.phone}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        />
      </Field>

      <fieldset className="grid gap-2">
        <legend className="mb-1 text-sm font-medium">Items</legend>
        {items.fields.map((f, i) => {
          const pErr = errors.items?.[i]?.product_id?.message
          const qErr = errors.items?.[i]?.quantity?.message
          return (
            <div key={f.id} className="grid grid-cols-[1fr_7rem_auto] items-start gap-2">
              <div>
                <Controller
                  control={form.control}
                  name={`items.${i}.product_id`}
                  render={({ field }) => (
                    <Select value={field.value} onValueChange={field.onChange} disabled={products.isLoading}>
                      <SelectTrigger aria-label={`Item ${i + 1} product`} aria-invalid={pErr ? true : undefined} className="w-full">
                        <SelectValue placeholder="Select product" />
                      </SelectTrigger>
                      <SelectContent>
                        {activeProducts.map((p) => (
                          <SelectItem key={p.id} value={p.id}>
                            {p.name} · {p.sku} ({p.unit})
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  )}
                />
                {pErr ? <p className="mt-1 text-xs text-destructive">{pErr}</p> : null}
              </div>
              <div>
                <Input
                  inputMode="decimal"
                  placeholder="Qty"
                  aria-label={`Item ${i + 1} quantity`}
                  aria-invalid={qErr ? true : undefined}
                  {...form.register(`items.${i}.quantity`)}
                />
                {qErr ? <p className="mt-1 text-xs text-destructive">{qErr}</p> : null}
              </div>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={`Remove item ${i + 1}`}
                disabled={items.fields.length === 1}
                onClick={() => items.remove(i)}
              >
                <Trash2Icon />
              </Button>
            </div>
          )
        })}
        {errors.items?.message || errors.items?.root?.message ? (
          <p role="alert" className="text-xs text-destructive">
            {errors.items?.message ?? errors.items?.root?.message}
          </p>
        ) : null}
        <Button type="button" variant="outline" size="sm" className="justify-self-start" onClick={() => items.append({ product_id: "", quantity: "" })}>
          <PlusIcon /> Add item
        </Button>
      </fieldset>

      <Field id="notes" label="Notes" optional error={errors.notes?.message}>
        <Textarea {...fieldA11y("notes", errors.notes?.message)} rows={2} {...form.register("notes")} />
      </Field>
    </FormDialog>
  )
}
