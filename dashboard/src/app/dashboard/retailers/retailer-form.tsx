"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useEffect } from "react"
import { Controller, useForm } from "react-hook-form"
import { toast } from "sonner"
import { z } from "zod"

import { Field, fieldA11y, FormDialog } from "@/components/common/form-dialog"
import { PERM, useCan, useDistributor } from "@/components/shell/session"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { Textarea } from "@/components/ui/textarea"
import { ApiError } from "@/lib/api/client"
import { qk } from "@/lib/api/keys"
import { retailersApi } from "@/lib/api/retailers"
import type { Retailer, RetailerUpdate } from "@/lib/api/types"
import { indianPhone, money } from "@/lib/validation"

const DEFAULT_LANG = "__default__"

const schema = z.object({
  name: z.string().trim().min(1, "Name is required").max(255),
  phone: indianPhone,
  address: z.string().trim().max(500).optional(),
  credit_limit: money("Credit limit"),
  preferred_language: z.string(),
  notifications_opt_out: z.boolean(),
})
type Input_ = z.input<typeof schema>
type Output = z.output<typeof schema>

export function RetailerFormDialog({
  open,
  onOpenChange,
  retailer,
  initialPhone,
  onSaved,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  retailer?: Retailer | null
  initialPhone?: string
  onSaved?: (r: Retailer) => void
}) {
  const qc = useQueryClient()
  const can = useCan()
  const canCredit = can(PERM.retailersCredit)
  const editing = !!retailer
  const distributor = useDistributor()
  const defaultLimit = String(Number(distributor.data?.default_credit_limit ?? 0))

  const form = useForm<Input_, unknown, Output>({
    resolver: zodResolver(schema),
    defaultValues: blank(),
  })

  useEffect(() => {
    if (open) form.reset(retailer ? fromRetailer(retailer) : { ...blank(), phone: initialPhone ?? "", credit_limit: defaultLimit })
  }, [open, retailer, initialPhone, defaultLimit, form])

  const save = useMutation({
    meta: { silentError: true },
    mutationFn: async (v: Output) => {
      if (retailer) {
        const body: RetailerUpdate = {
          name: v.name,
          phone: v.phone,
          address: v.address || null,
          preferred_language: v.preferred_language === DEFAULT_LANG ? null : (v.preferred_language as RetailerUpdate["preferred_language"]),
          notifications_opt_out: v.notifications_opt_out,
        }
        if (canCredit && Number(v.credit_limit) !== Number(retailer.credit_limit)) body.credit_limit = v.credit_limit
        return retailersApi.update(retailer.id, body)
      }
      return retailersApi.create({
        name: v.name,
        phone: v.phone,
        address: v.address || null,
        ...(canCredit ? { credit_limit: v.credit_limit } : {}),
      })
    },
    onSuccess: (r) => {
      toast.success(editing ? "Retailer updated." : `${r.name} added.`)
      qc.invalidateQueries({ queryKey: qk.retailers })
      qc.invalidateQueries({ queryKey: ["analytics"] })
      qc.invalidateQueries({ queryKey: qk.onboarding })
      onOpenChange(false)
      onSaved?.(r)
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 409) {
        form.setError("phone", { message: err.message || "A retailer with this phone number already exists." })
        return
      }
      if (err instanceof ApiError && err.status === 422) {
        const phoneErr = err.fieldErrors.find((f) => f.field.includes("phone"))
        if (phoneErr) {
          form.setError("phone", { message: "The server rejected this phone number. Check it and try again." })
          return
        }
      }
      toast.error(err instanceof Error ? err.message : "Couldn't save the retailer.")
    },
  })

  const e = form.formState.errors
  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title={editing ? "Edit retailer" : "Add retailer"}
      description={editing ? undefined : "Retailers order through WhatsApp from this phone number."}
      submitLabel={editing ? "Save changes" : "Add retailer"}
      pending={save.isPending}
      onSubmit={form.handleSubmit((v) => save.mutate(v))}
    >
      <Field id="r-name" label="Shop name" error={e.name?.message}>
        <Input {...fieldA11y("r-name", e.name?.message)} autoComplete="organization" {...form.register("name")} />
      </Field>
      <Field id="r-phone" label="WhatsApp phone" error={e.phone?.message} hint="10-digit Indian number; +91 is added automatically.">
        <Input {...fieldA11y("r-phone", e.phone?.message)} type="tel" inputMode="tel" placeholder="98765 43210" {...form.register("phone")} />
      </Field>
      <Field id="r-address" label="Address" optional error={e.address?.message}>
        <Textarea {...fieldA11y("r-address", e.address?.message)} rows={2} {...form.register("address")} />
      </Field>
      <Field
        id="r-limit"
        label="Credit limit (₹)"
        error={e.credit_limit?.message}
        hint={canCredit ? "Orders that would exceed this need owner approval. 0 means no credit." : "Only the owner can change credit limits."}
      >
        <Input {...fieldA11y("r-limit", e.credit_limit?.message)} inputMode="decimal" disabled={!canCredit} {...form.register("credit_limit")} />
      </Field>
      {editing ? (
        <>
          <Field id="r-lang" label="Message language">
            <Controller
              control={form.control}
              name="preferred_language"
              render={({ field }) => (
                <Select value={field.value} onValueChange={field.onChange}>
                  <SelectTrigger id="r-lang" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={DEFAULT_LANG}>Distributor default</SelectItem>
                    <SelectItem value="EN">English</SelectItem>
                    <SelectItem value="HI">Hindi</SelectItem>
                    <SelectItem value="HINGLISH">Hinglish</SelectItem>
                  </SelectContent>
                </Select>
              )}
            />
          </Field>
          <div className="flex items-center justify-between gap-4 rounded-md border px-3 py-2.5">
            <div>
              <label htmlFor="r-optout" className="text-sm font-medium">
                Opted out of notifications
              </label>
              <p className="text-xs text-muted-foreground">No automatic WhatsApp updates or reminders.</p>
            </div>
            <Controller
              control={form.control}
              name="notifications_opt_out"
              render={({ field }) => <Switch id="r-optout" checked={field.value} onCheckedChange={field.onChange} />}
            />
          </div>
        </>
      ) : null}
    </FormDialog>
  )
}

function blank(): Input_ {
  return { name: "", phone: "", address: "", credit_limit: "0", preferred_language: DEFAULT_LANG, notifications_opt_out: false }
}

function fromRetailer(r: Retailer): Input_ {
  return {
    name: r.name,
    phone: r.phone,
    address: r.address ?? "",
    credit_limit: String(Number(r.credit_limit)),
    preferred_language: r.preferred_language ?? DEFAULT_LANG,
    notifications_opt_out: r.notifications_opt_out,
  }
}
