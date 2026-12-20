"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { Controller, useForm } from "react-hook-form"
import { z } from "zod"

import { Field, fieldA11y } from "@/components/common/form-dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { authApi } from "@/lib/api/auth"
import { qk } from "@/lib/api/keys"
import { settingsApi } from "@/lib/api/settings"
import type { Distributor, NotificationSettings } from "@/lib/api/types"
import { money } from "@/lib/validation"

const schema = z.object({
  default_credit_limit: money("Credit limit"),
  default_language: z.enum(["EN", "HI", "HINGLISH"]),
  quotation_validity_hours: z
    .string()
    .trim()
    .refine((v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 2160), "Whole number from 1 to 2160, or empty"),
  quotation_followup_enabled: z.boolean(),
})
type Values = z.infer<typeof schema>

/** The setup wizard's configuration step: settings the backend already applies, nothing more. */
export function OrderPreferencesForm({ distributor, settings, onSaved }: { distributor: Distributor; settings: NotificationSettings; onSaved: () => void }) {
  const qc = useQueryClient()
  const form = useForm<Values>({
    resolver: zodResolver(schema),
    defaultValues: {
      default_credit_limit: String(Number(distributor.default_credit_limit)),
      default_language: settings.default_language,
      quotation_validity_hours: settings.quotation_validity_hours?.toString() ?? "",
      quotation_followup_enabled: settings.quotation_followup_enabled,
    },
  })
  const save = useMutation({
    mutationFn: async (v: Values) => {
      qc.setQueryData(qk.distributor, await authApi.updateDistributor({ default_credit_limit: v.default_credit_limit }))
      qc.setQueryData(
        qk.notificationSettings,
        await settingsApi.updateNotificationSettings({
          default_language: v.default_language,
          quotation_validity_hours: v.quotation_validity_hours === "" ? null : Number(v.quotation_validity_hours),
          quotation_followup_enabled: v.quotation_followup_enabled,
        }),
      )
    },
    onSuccess: onSaved,
  })
  const e = form.formState.errors
  return (
    <form onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate className="grid gap-4 p-4">
      <p className="rounded-md bg-muted px-3 py-2 text-sm text-muted-foreground">
        Every WhatsApp order waits for you or your staff to confirm it. Stock is reserved only then, and orders above a retailer’s credit limit need the owner’s approval.
      </p>
      <Field id="op-credit" label="Default credit limit for new retailers (₹)" error={e.default_credit_limit?.message} hint="0 means no credit. You can set a different limit for each retailer.">
        <Input {...fieldA11y("op-credit", e.default_credit_limit?.message)} inputMode="decimal" {...form.register("default_credit_limit")} />
      </Field>
      <div className="grid items-start gap-4 sm:grid-cols-2">
        <Field id="op-lang" label="Message language">
          <Controller
            control={form.control}
            name="default_language"
            render={({ field }) => (
              <Select value={field.value} onValueChange={field.onChange}>
                <SelectTrigger id="op-lang" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="EN">English</SelectItem>
                  <SelectItem value="HI">Hindi</SelectItem>
                  <SelectItem value="HINGLISH">Hinglish</SelectItem>
                </SelectContent>
              </Select>
            )}
          />
        </Field>
        <Field id="op-valid" label="Quotations are valid for (hours)" optional error={e.quotation_validity_hours?.message} hint="Empty uses the standard time.">
          <Input {...fieldA11y("op-valid", e.quotation_validity_hours?.message)} inputMode="numeric" {...form.register("quotation_validity_hours")} />
        </Field>
      </div>
      <div className="flex items-center justify-between gap-4 rounded-md border px-3 py-2.5">
        <div>
          <label htmlFor="op-follow" className="text-sm font-medium">
            Remind retailers about open quotations
          </label>
          <p className="text-xs text-muted-foreground">One reminder if a retailer doesn’t answer.</p>
        </div>
        <Controller
          control={form.control}
          name="quotation_followup_enabled"
          render={({ field }) => <Switch id="op-follow" checked={field.value} onCheckedChange={field.onChange} />}
        />
      </div>
      <Button type="submit" className="justify-self-end" disabled={save.isPending}>
        {save.isPending ? "Saving…" : "Save and continue"}
      </Button>
    </form>
  )
}
