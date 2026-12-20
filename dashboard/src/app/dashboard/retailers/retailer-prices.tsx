"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { Controller, useForm } from "react-hook-form"
import { toast } from "sonner"
import { z } from "zod"

import { ErrorState } from "@/components/common/error-state"
import { Field, fieldA11y } from "@/components/common/form-dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useProducts } from "@/hooks/use-lookups"
import { qk } from "@/lib/api/keys"
import { retailersApi } from "@/lib/api/retailers"
import { formatINR } from "@/lib/format"
import { money } from "@/lib/validation"

const schema = z.object({ product_id: z.string().min(1, "Choose a product"), price: money("Price") })
type Values = z.infer<typeof schema>

/** Prices that replace the base price for one retailer. */
export function RetailerPrices({ retailerId, editable }: { retailerId: string; editable: boolean }) {
  const qc = useQueryClient()
  const products = useProducts()
  const key = [...qk.retailer(retailerId), "prices"]
  const prices = useQuery({ queryKey: key, queryFn: ({ signal }) => retailersApi.prices(retailerId, signal) })
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: { product_id: "", price: "" } })
  const rows = prices.data?.rows ?? []

  const save = useMutation({
    mutationFn: (v: Values) => retailersApi.setPrice(retailerId, v.product_id, v.price, rows.find((p) => p.product_id === v.product_id)?.id),
    onSuccess: () => {
      toast.success("Special price saved.")
      form.reset({ product_id: "", price: "" })
      qc.invalidateQueries({ queryKey: key })
    },
  })
  const remove = useMutation({
    mutationFn: retailersApi.removePrice,
    onSuccess: () => qc.invalidateQueries({ queryKey: key }),
  })
  const e = form.formState.errors

  return (
    <section>
      <h3 className="mb-2 text-sm font-semibold">Special prices</h3>
      {prices.error ? (
        <ErrorState error={prices.error} onRetry={() => prices.refetch()} />
      ) : (
        <div className="rounded-md border">
          {rows.length ? (
            <ul className="divide-y">
              {rows.map((p) => {
                const product = products.byId.get(p.product_id)
                return (
                  <li key={p.id} className="flex items-center justify-between gap-3 px-3 py-2 text-sm">
                    <span className="min-w-0 flex-1 truncate">{product?.name ?? "—"}</span>
                    <span className="text-xs text-muted-foreground">{product ? `base ${formatINR(product.base_price)}` : ""}</span>
                    <span className="tabular font-medium">{formatINR(p.price)}</span>
                    {editable ? (
                      <Button size="xs" variant="ghost" aria-label={`Remove special price for ${product?.name ?? "product"}`} disabled={remove.isPending} onClick={() => remove.mutate(p.id)}>
                        Remove
                      </Button>
                    ) : null}
                  </li>
                )
              })}
            </ul>
          ) : (
            <p className="px-3 py-3 text-sm text-muted-foreground">{prices.isLoading ? "Loading…" : "None. This retailer pays base prices."}</p>
          )}
          {editable ? (
            <form onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate className="grid items-start gap-3 border-t p-3 sm:grid-cols-[1fr_7rem_auto]">
              <Field id="sp-product" label="Product" error={e.product_id?.message}>
                <Controller
                  control={form.control}
                  name="product_id"
                  render={({ field }) => (
                    <Select value={field.value} onValueChange={field.onChange}>
                      <SelectTrigger {...fieldA11y("sp-product", e.product_id?.message)} className="w-full">
                        <SelectValue placeholder="Select" />
                      </SelectTrigger>
                      <SelectContent>
                        {(products.rows ?? [])
                          .filter((p) => p.is_active)
                          .map((p) => (
                            <SelectItem key={p.id} value={p.id}>
                              {p.name}
                            </SelectItem>
                          ))}
                      </SelectContent>
                    </Select>
                  )}
                />
              </Field>
              <Field id="sp-price" label="Price (₹)" error={e.price?.message}>
                <Input {...fieldA11y("sp-price", e.price?.message)} inputMode="decimal" {...form.register("price")} />
              </Field>
              <Button type="submit" variant="outline" className="sm:mt-6.5" disabled={save.isPending}>
                {save.isPending ? "Saving…" : "Set price"}
              </Button>
            </form>
          ) : null}
        </div>
      )}
    </section>
  )
}
