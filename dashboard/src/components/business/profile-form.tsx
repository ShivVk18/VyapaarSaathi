"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useId } from "react"
import { useForm } from "react-hook-form"
import { toast } from "sonner"
import { z } from "zod"

import { Field, fieldA11y } from "@/components/common/form-dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { authApi } from "@/lib/api/auth"
import { qk } from "@/lib/api/keys"
import type { Distributor } from "@/lib/api/types"

const schema = z.object({
  name: z.string().trim().min(1, "Name is required").max(150),
  business_name: z.string().trim().min(1, "Business name is required").max(200),
  email: z.union([z.literal(""), z.string().trim().email("Enter a valid email")]),
  address: z.string().trim().max(500),
  city: z.string().trim().max(100),
  state: z.string().trim().max(100),
  gstin: z
    .string()
    .trim()
    .toUpperCase()
    .refine((v) => v === "" || /^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$/.test(v), "Enter a valid 15-character GSTIN"),
})
type Values = z.infer<typeof schema>

const values = (d: Distributor): Values => ({
  name: d.name,
  business_name: d.business_name,
  email: d.email ?? "",
  address: d.address ?? "",
  city: d.city ?? "",
  state: d.state ?? "",
  gstin: d.gstin ?? "",
})

/** Edits the business profile. With onSaved (the setup wizard) it can be submitted unchanged. */
export function ProfileForm({ distributor, editable = true, submitLabel = "Save profile", onSaved, children }: {
  distributor: Distributor
  editable?: boolean
  submitLabel?: string
  onSaved?: () => void
  children?: React.ReactNode
}) {
  const uid = useId() // the settings page can stay mounted behind the setup wizard
  const qc = useQueryClient()
  const form = useForm<Values>({ resolver: zodResolver(schema), values: values(distributor), resetOptions: { keepDirtyValues: true } })
  const save = useMutation({
    mutationFn: (v: Values) =>
      authApi.updateDistributor({
        name: v.name,
        business_name: v.business_name,
        email: v.email || null,
        address: v.address || null,
        city: v.city || null,
        state: v.state || null,
        gstin: v.gstin || null,
      }),
    onSuccess: (data) => {
      qc.setQueryData(qk.distributor, data)
      form.reset(values(data))
      if (onSaved) onSaved()
      else toast.success("Business profile saved.")
    },
  })
  const e = form.formState.errors
  const field = (name: keyof Values, label: string, props: React.ComponentProps<typeof Input> & { optional?: boolean; hint?: string } = {}) => {
    const { optional, hint, ...input } = props
    return (
      <Field id={`${uid}-${name}`} label={label} optional={optional} hint={hint} error={e[name]?.message}>
        <Input {...fieldA11y(`${uid}-${name}`, e[name]?.message)} {...input} disabled={!editable} {...form.register(name)} />
      </Field>
    )
  }

  return (
    <form onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate className="grid gap-4 p-4">
      <div className="grid gap-4 sm:grid-cols-2">
        {field("business_name", "Business name")}
        {field("name", "Contact name")}
      </div>
      {field("email", "Business email", { type: "email", optional: true })}
      {field("address", "Address", { optional: true, autoComplete: "street-address" })}
      <div className="grid gap-4 sm:grid-cols-2">
        {field("city", "City", { optional: true })}
        {field("state", "State", { optional: true })}
      </div>
      {field("gstin", "GSTIN", { optional: true, spellCheck: false, hint: "15 characters, if your business is registered for GST." })}
      {children}
      {editable ? (
        <Button type="submit" className={onSaved ? "justify-self-end" : "justify-self-start"} disabled={save.isPending || (!onSaved && !form.formState.isDirty)}>
          {save.isPending ? "Saving…" : submitLabel}
        </Button>
      ) : (
        <p className="text-xs text-muted-foreground">Only the owner can edit the business profile.</p>
      )}
    </form>
  )
}
