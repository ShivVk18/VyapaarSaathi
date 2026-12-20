"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import { Controller, useForm } from "react-hook-form"
import { toast } from "sonner"
import { z } from "zod"

import { ConfirmDialog } from "@/components/common/confirm-dialog"
import { Field, fieldA11y, FormDialog } from "@/components/common/form-dialog"
import { StatusBadge } from "@/components/common/status-badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { useCategories } from "@/hooks/use-lookups"
import { ApiError } from "@/lib/api/client"
import { qk } from "@/lib/api/keys"
import { categoriesApi, productsApi } from "@/lib/api/products"
import type { Category, Product } from "@/lib/api/types"
import { money } from "@/lib/validation"

const productSchema = z.object({
  name: z.string().trim().min(1, "Name is required").max(255),
  sku: z.string().trim().min(1, "SKU is required").max(100),
  category_id: z.string().min(1, "Choose a category"),
  brand: z.string().trim().max(255).optional(),
  unit: z.string().trim().min(1, "Unit is required, e.g. carton, packet, kg").max(50),
  base_price: money("Base price"),
})
type ProductValues = z.infer<typeof productSchema>

export function ProductFormDialog({
  open,
  onOpenChange,
  product,
  onSaved,
}: {
  open: boolean
  onOpenChange: (o: boolean) => void
  product?: Product | null
  onSaved?: (p: Product) => void
}) {
  const qc = useQueryClient()
  const categories = useCategories()
  const form = useForm<ProductValues>({ resolver: zodResolver(productSchema) })

  useEffect(() => {
    if (!open) return
    form.reset(
      product
        ? {
            name: product.name,
            sku: product.sku,
            category_id: product.category_id,
            brand: product.brand ?? "",
            unit: product.unit,
            base_price: String(Number(product.base_price)),
          }
        : { name: "", sku: "", category_id: "", brand: "", unit: "", base_price: "" },
    )
  }, [open, product, form])

  const save = useMutation({
    meta: { silentError: true },
    mutationFn: (v: ProductValues) => {
      const body = { ...v, brand: v.brand || null }
      return product ? productsApi.update(product.id, body) : productsApi.create(body)
    },
    onSuccess: (p) => {
      toast.success(product ? "Product updated." : `${p.name} added to the catalog.`)
      qc.invalidateQueries({ queryKey: qk.products })
      qc.invalidateQueries({ queryKey: qk.onboarding })
      onOpenChange(false)
      onSaved?.(p)
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 409) form.setError("sku", { message: err.message || "This SKU is already used." })
      else toast.error(err instanceof Error ? err.message : "Couldn't save the product.")
    },
  })

  const e = form.formState.errors
  const activeCategories = (categories.rows ?? []).filter((c) => c.is_active || c.id === product?.category_id)

  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title={product ? "Edit product" : "Add product"}
      submitLabel={product ? "Save changes" : "Add product"}
      pending={save.isPending}
      onSubmit={form.handleSubmit((v) => save.mutate(v))}
      wide
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field id="p-name" label="Product name" error={e.name?.message}>
          <Input {...fieldA11y("p-name", e.name?.message)} {...form.register("name")} />
        </Field>
        <Field id="p-sku" label="SKU" error={e.sku?.message}>
          <Input {...fieldA11y("p-sku", e.sku?.message)} spellCheck={false} {...form.register("sku")} />
        </Field>
        <Field id="p-category" label="Category" error={e.category_id?.message} hint={!categories.isLoading && activeCategories.length === 0 ? "Create a category first (Manage categories)." : undefined}>
          <Controller
            control={form.control}
            name="category_id"
            render={({ field }) => (
              <Select value={field.value} onValueChange={field.onChange}>
                <SelectTrigger {...fieldA11y("p-category", e.category_id?.message)} className="w-full">
                  <SelectValue placeholder={categories.isLoading ? "Loading…" : "Select category"} />
                </SelectTrigger>
                <SelectContent>
                  {activeCategories.map((c) => (
                    <SelectItem key={c.id} value={c.id}>
                      {c.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            )}
          />
        </Field>
        <Field id="p-brand" label="Brand" optional error={e.brand?.message}>
          <Input {...fieldA11y("p-brand", e.brand?.message)} {...form.register("brand")} />
        </Field>
        <Field id="p-unit" label="Selling unit" error={e.unit?.message} hint="e.g. carton, packet, kg">
          <Input {...fieldA11y("p-unit", e.unit?.message)} {...form.register("unit")} />
        </Field>
        <Field id="p-price" label="Base price (₹ per unit)" error={e.base_price?.message} hint="Retailer-specific prices override this.">
          <Input {...fieldA11y("p-price", e.base_price?.message)} inputMode="decimal" {...form.register("base_price")} />
        </Field>
      </div>
    </FormDialog>
  )
}

const categorySchema = z.object({
  name: z.string().trim().min(1, "Name is required").max(255),
  description: z.string().trim().max(500).optional(),
})

export function CategoriesDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const qc = useQueryClient()
  const categories = useCategories()
  const [editing, setEditing] = useState<Category | null>(null)
  const [deactivating, setDeactivating] = useState<Category | null>(null)
  const form = useForm<z.infer<typeof categorySchema>>({ resolver: zodResolver(categorySchema), defaultValues: { name: "", description: "" } })

  const invalidate = () => qc.invalidateQueries({ queryKey: qk.categories })
  const save = useMutation({
    mutationFn: (v: z.infer<typeof categorySchema>) =>
      editing
        ? categoriesApi.update(editing.id, { name: v.name, description: v.description || null })
        : categoriesApi.create({ name: v.name, description: v.description || null }),
    onSuccess: () => {
      toast.success(editing ? "Category renamed." : "Category added.")
      setEditing(null)
      form.reset({ name: "", description: "" })
      invalidate()
    },
  })
  const deactivate = useMutation({
    mutationFn: (c: Category) => categoriesApi.deactivate(c.id),
    onSuccess: () => {
      toast.success("Category deactivated.")
      setDeactivating(null)
      invalidate()
    },
  })

  const e = form.formState.errors
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Categories</DialogTitle>
          <DialogDescription>Group products for filtering and reports.</DialogDescription>
        </DialogHeader>
        <form onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate className="grid gap-2 rounded-md border p-3">
          <p className="text-sm font-medium">{editing ? `Rename “${editing.name}”` : "New category"}</p>
          <Field id="c-name" label="Name" error={e.name?.message}>
            <Input {...fieldA11y("c-name", e.name?.message)} {...form.register("name")} />
          </Field>
          <Field id="c-desc" label="Description" optional>
            <Input id="c-desc" {...form.register("description")} />
          </Field>
          <div className="flex gap-2">
            <Button type="submit" size="sm" disabled={save.isPending}>
              {save.isPending ? "Saving…" : editing ? "Save" : "Add category"}
            </Button>
            {editing ? (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => {
                  setEditing(null)
                  form.reset({ name: "", description: "" })
                }}
              >
                Cancel
              </Button>
            ) : null}
          </div>
        </form>
        <ul className="max-h-72 divide-y overflow-y-auto rounded-md border">
          {categories.isLoading ? (
            <li className="px-3 py-3 text-sm text-muted-foreground">Loading…</li>
          ) : !categories.rows?.length ? (
            <li className="px-3 py-3 text-sm text-muted-foreground">No categories yet.</li>
          ) : (
            categories.rows.map((c) => (
              <li key={c.id} className="flex items-center justify-between gap-2 px-3 py-2 text-sm">
                <span className="min-w-0">
                  <span className="font-medium">{c.name}</span>
                  {c.description ? <span className="block truncate text-xs text-muted-foreground">{c.description}</span> : null}
                </span>
                <span className="flex shrink-0 items-center gap-1">
                  {!c.is_active ? <StatusBadge status="INACTIVE" label="Inactive" /> : null}
                  <Button
                    size="xs"
                    variant="ghost"
                    onClick={() => {
                      setEditing(c)
                      form.reset({ name: c.name, description: c.description ?? "" })
                    }}
                  >
                    Edit
                  </Button>
                  {c.is_active ? (
                    <Button size="xs" variant="ghost" className="text-destructive" onClick={() => setDeactivating(c)}>
                      Deactivate
                    </Button>
                  ) : null}
                </span>
              </li>
            ))
          )}
        </ul>
        <ConfirmDialog
          open={!!deactivating}
          onOpenChange={(o) => !o && setDeactivating(null)}
          title={`Deactivate “${deactivating?.name}”?`}
          description="Existing products keep this category, but no new products can be added to it."
          confirmLabel="Deactivate"
          destructive
          pending={deactivate.isPending}
          onConfirm={() => deactivating && deactivate.mutate(deactivating)}
        />
      </DialogContent>
    </Dialog>
  )
}
