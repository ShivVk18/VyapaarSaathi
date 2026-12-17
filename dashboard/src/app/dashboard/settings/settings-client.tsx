"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useRouter } from "next/navigation"
import { useEffect } from "react"
import { Controller, useForm } from "react-hook-form"
import { toast } from "sonner"
import { z } from "zod"

import { ErrorState } from "@/components/common/error-state"
import { Field, fieldA11y } from "@/components/common/form-dialog"
import { TableSkeleton } from "@/components/common/loading-skeleton"
import { PageHeader } from "@/components/common/page-header"
import { KeyValue, Panel } from "@/components/common/panel"
import { PERM, useCan, useDistributor, useMe } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Switch } from "@/components/ui/switch"
import { authApi, logout } from "@/lib/api/auth"
import { ApiError } from "@/lib/api/client"
import { qk } from "@/lib/api/keys"
import { settingsApi } from "@/lib/api/settings"
import type { NotificationSettings } from "@/lib/api/types"
import { formatDate } from "@/lib/format"

const TIMEZONES = ["Asia/Kolkata", "Asia/Dubai", "Asia/Kathmandu", "Asia/Dhaka", "Asia/Singapore", "UTC"]

export function SettingsClient() {
  return (
    <div className="space-y-5">
      <PageHeader title="Settings" description="Business profile, your account, and how the platform notifies retailers." />
      <div className="grid gap-4 xl:grid-cols-2">
        <DistributorProfile />
        <UserProfile />
        <BusinessPreferences />
        <div className="space-y-4">
          <Panel title="Team" description="People who can sign in to this dashboard.">
            <div className="px-4 py-4 text-sm">
              <p className="font-medium">Coming soon</p>
              <p className="mt-1 text-muted-foreground">
                The API doesn’t list or invite users yet. Owners can add staff from the backend command line (<code className="font-mono text-xs">python -m src.cli create-user</code>).
              </p>
            </div>
          </Panel>
          <Panel title="WhatsApp integration">
            <div className="px-4 py-4 text-sm">
              <p className="font-medium">Status not available</p>
              <p className="mt-1 text-muted-foreground">
                The API doesn’t report the WhatsApp connection status yet. Once connected, incoming chats appear under Conversations.
              </p>
            </div>
          </Panel>
        </div>
      </div>
    </div>
  )
}

const distributorSchema = z.object({
  name: z.string().trim().min(1, "Name is required").max(255),
  business_name: z.string().trim().min(1, "Business name is required").max(255),
  email: z.union([z.literal(""), z.string().trim().email("Enter a valid email")]),
})

function DistributorProfile() {
  const can = useCan()
  const qc = useQueryClient()
  const d = useDistributor()
  const editable = can(PERM.distributorManage)
  const form = useForm<z.infer<typeof distributorSchema>>({ resolver: zodResolver(distributorSchema) })
  useEffect(() => {
    if (d.data) form.reset({ name: d.data.name, business_name: d.data.business_name, email: d.data.email ?? "" })
  }, [d.data, form])
  const save = useMutation({
    mutationFn: (v: z.infer<typeof distributorSchema>) => authApi.updateDistributor({ ...v, email: v.email || null }),
    onSuccess: (data) => {
      qc.setQueryData(qk.distributor, data)
      toast.success("Business profile saved.")
    },
  })
  const e = form.formState.errors

  return (
    <Panel title="Business profile">
      {d.isLoading ? (
        <TableSkeleton rows={4} columns={2} />
      ) : d.error ? (
        <ErrorState error={d.error} onRetry={() => d.refetch()} />
      ) : d.data ? (
        <form onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate className="grid gap-4 p-4">
          <Field id="d-bname" label="Business name" error={e.business_name?.message}>
            <Input {...fieldA11y("d-bname", e.business_name?.message)} disabled={!editable} {...form.register("business_name")} />
          </Field>
          <Field id="d-name" label="Contact name" error={e.name?.message}>
            <Input {...fieldA11y("d-name", e.name?.message)} disabled={!editable} {...form.register("name")} />
          </Field>
          <Field id="d-email" label="Business email" optional error={e.email?.message}>
            <Input {...fieldA11y("d-email", e.email?.message)} type="email" disabled={!editable} {...form.register("email")} />
          </Field>
          <dl className="divide-y rounded-md border px-3">
            <KeyValue label="WhatsApp business phone">{d.data.phone}</KeyValue>
            <KeyValue label="Distributor ID">
              <code className="font-mono text-xs">{d.data.id}</code>
            </KeyValue>
            <KeyValue label="Member since">{formatDate(d.data.created_at)}</KeyValue>
          </dl>
          {editable ? (
            <Button type="submit" className="justify-self-start" disabled={save.isPending || !form.formState.isDirty}>
              {save.isPending ? "Saving…" : "Save profile"}
            </Button>
          ) : (
            <p className="text-xs text-muted-foreground">Only the owner can edit the business profile.</p>
          )}
        </form>
      ) : null}
    </Panel>
  )
}

const passwordSchema = z
  .object({
    current_password: z.string().min(1, "Enter your current password"),
    new_password: z.string().min(8, "Use at least 8 characters").max(128),
    confirm: z.string(),
  })
  .refine((v) => v.new_password === v.confirm, { path: ["confirm"], message: "Passwords don’t match" })

function UserProfile() {
  const me = useMe()
  const qc = useQueryClient()
  const router = useRouter()
  const form = useForm<z.infer<typeof passwordSchema>>({ resolver: zodResolver(passwordSchema), defaultValues: { current_password: "", new_password: "", confirm: "" } })
  const change = useMutation({
    meta: { silentError: true },
    mutationFn: (v: z.infer<typeof passwordSchema>) => authApi.changePassword({ current_password: v.current_password, new_password: v.new_password }),
    onSuccess: async () => {
      // The backend revokes every session for this user, including this one.
      toast.success("Password changed. Please sign in again with your new password.")
      await logout()
      qc.clear()
      router.replace("/login")
    },
    onError: (err) => {
      if (err instanceof ApiError && err.code === "INVALID_CREDENTIALS") {
        form.setError("current_password", { message: err.message })
      } else if (err instanceof ApiError && (err.code === "WEAK_PASSWORD" || err.status === 422)) {
        const reasons = Array.isArray(err.details.reasons) ? ` (${(err.details.reasons as string[]).join("; ")})` : ""
        form.setError("new_password", { message: `${err.message}${reasons}` })
      } else toast.error(err instanceof Error ? err.message : "Couldn't change the password.")
    },
  })
  const e = form.formState.errors
  return (
    <Panel title="Your account">
      {me.isLoading ? (
        <TableSkeleton rows={3} columns={2} />
      ) : me.error ? (
        <ErrorState error={me.error} onRetry={() => me.refetch()} />
      ) : me.data ? (
        <div className="grid gap-4 p-4">
          <dl className="divide-y rounded-md border px-3">
            <KeyValue label="Name">{me.data.name}</KeyValue>
            <KeyValue label="Email">{me.data.email}</KeyValue>
            <KeyValue label="Role">{me.data.role === "OWNER" ? "Owner" : "Staff"}</KeyValue>
          </dl>
          <form onSubmit={form.handleSubmit((v) => change.mutate(v))} noValidate className="grid gap-3">
            <p className="text-sm font-semibold">Change password</p>
            <Field id="pw-cur" label="Current password" error={e.current_password?.message}>
              <Input {...fieldA11y("pw-cur", e.current_password?.message)} type="password" autoComplete="current-password" {...form.register("current_password")} />
            </Field>
            <Field id="pw-new" label="New password" error={e.new_password?.message}>
              <Input {...fieldA11y("pw-new", e.new_password?.message)} type="password" autoComplete="new-password" {...form.register("new_password")} />
            </Field>
            <Field id="pw-confirm" label="Confirm new password" error={e.confirm?.message}>
              <Input {...fieldA11y("pw-confirm", e.confirm?.message)} type="password" autoComplete="new-password" {...form.register("confirm")} />
            </Field>
            <Button type="submit" variant="outline" className="justify-self-start" disabled={change.isPending}>
              {change.isPending ? "Changing…" : "Change password"}
            </Button>
          </form>
        </div>
      ) : null}
    </Panel>
  )
}

const optInt = (min: number, max: number) =>
  z
    .string()
    .trim()
    .refine((v) => v === "" || (/^\d+$/.test(v) && Number(v) >= min && Number(v) <= max), `Whole number from ${min} to ${max}, or empty to turn off`)

const reqInt = (min: number, max: number) => z.string().trim().refine((v) => /^\d+$/.test(v) && Number(v) >= min && Number(v) <= max, `Whole number from ${min} to ${max}`)

const prefsSchema = z.object({
  timezone: z.string().min(1),
  default_language: z.enum(["EN", "HI", "HINGLISH"]),
  retailer_notifications_enabled: z.boolean(),
  quiet_hours_start: z.string(),
  quiet_hours_end: z.string(),
  approval_reminder_minutes: optInt(1, 10080),
  processing_reminder_hours: optInt(1, 720),
  exception_followup_minutes: optInt(1, 10080),
  payment_terms_days: optInt(0, 365),
  payment_reminder_days_before: reqInt(0, 30),
  overdue_reminder_interval_days: reqInt(1, 90),
  overdue_reminder_max: reqInt(0, 12),
}).refine((v) => (v.quiet_hours_start === "") === (v.quiet_hours_end === ""), { path: ["quiet_hours_end"], message: "Set both start and end, or neither" })
type Prefs = z.infer<typeof prefsSchema>

const toForm = (s: NotificationSettings): Prefs => ({
  timezone: s.timezone,
  default_language: s.default_language,
  retailer_notifications_enabled: s.retailer_notifications_enabled,
  quiet_hours_start: s.quiet_hours_start?.slice(0, 5) ?? "",
  quiet_hours_end: s.quiet_hours_end?.slice(0, 5) ?? "",
  approval_reminder_minutes: s.approval_reminder_minutes?.toString() ?? "",
  processing_reminder_hours: s.processing_reminder_hours?.toString() ?? "",
  exception_followup_minutes: s.exception_followup_minutes?.toString() ?? "",
  payment_terms_days: s.payment_terms_days?.toString() ?? "",
  payment_reminder_days_before: String(s.payment_reminder_days_before),
  overdue_reminder_interval_days: String(s.overdue_reminder_interval_days),
  overdue_reminder_max: String(s.overdue_reminder_max),
})
const n = (v: string) => (v === "" ? null : Number(v))

function BusinessPreferences() {
  const can = useCan()
  const qc = useQueryClient()
  const editable = can(PERM.notificationsManage)
  const settings = useQuery({ queryKey: qk.notificationSettings, queryFn: settingsApi.notificationSettings })
  const form = useForm<Prefs>({ resolver: zodResolver(prefsSchema) })
  useEffect(() => {
    if (settings.data) form.reset(toForm(settings.data))
  }, [settings.data, form])

  const save = useMutation({
    mutationFn: (v: Prefs) =>
      settingsApi.updateNotificationSettings({
        timezone: v.timezone,
        default_language: v.default_language,
        retailer_notifications_enabled: v.retailer_notifications_enabled,
        quiet_hours_start: v.quiet_hours_start || null,
        quiet_hours_end: v.quiet_hours_end || null,
        approval_reminder_minutes: n(v.approval_reminder_minutes),
        processing_reminder_hours: n(v.processing_reminder_hours),
        exception_followup_minutes: n(v.exception_followup_minutes),
        payment_terms_days: n(v.payment_terms_days),
        payment_reminder_days_before: Number(v.payment_reminder_days_before),
        overdue_reminder_interval_days: Number(v.overdue_reminder_interval_days),
        overdue_reminder_max: Number(v.overdue_reminder_max),
      }),
    onSuccess: (data) => {
      qc.setQueryData(qk.notificationSettings, data)
      qc.invalidateQueries({ queryKey: ["analytics"] })
      toast.success("Preferences saved.")
    },
  })
  const e = form.formState.errors
  const tzOptions = settings.data && !TIMEZONES.includes(settings.data.timezone) ? [settings.data.timezone, ...TIMEZONES] : TIMEZONES

  const num = (name: keyof Prefs, label: string, hint?: string) => (
    <Field id={`np-${name}`} label={label} error={e[name]?.message} hint={hint}>
      <Input {...fieldA11y(`np-${name}`, e[name]?.message)} inputMode="numeric" disabled={!editable} {...form.register(name)} />
    </Field>
  )

  return (
    <Panel title="Business preferences & notifications" description="Timezone for reports, retailer message language, reminders and payment terms." className="xl:row-span-2">
      {settings.isLoading ? (
        <TableSkeleton rows={8} columns={2} />
      ) : settings.error ? (
        <ErrorState error={settings.error} onRetry={() => settings.refetch()} />
      ) : (
        <form onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate className="grid gap-4 p-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="np-tz" label="Timezone" hint="Used for “today”, reports and quiet hours.">
              <Controller
                control={form.control}
                name="timezone"
                render={({ field }) => (
                  <Select value={field.value} onValueChange={field.onChange} disabled={!editable}>
                    <SelectTrigger id="np-tz" className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {tzOptions.map((tz) => (
                        <SelectItem key={tz} value={tz}>
                          {tz}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                )}
              />
            </Field>
            <Field id="np-lang" label="Default message language">
              <Controller
                control={form.control}
                name="default_language"
                render={({ field }) => (
                  <Select value={field.value} onValueChange={field.onChange} disabled={!editable}>
                    <SelectTrigger id="np-lang" className="w-full">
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
          </div>

          <div className="flex items-center justify-between gap-4 rounded-md border px-3 py-2.5">
            <div>
              <label htmlFor="np-enabled" className="text-sm font-medium">
                WhatsApp notifications to retailers
              </label>
              <p className="text-xs text-muted-foreground">Order confirmations, dispatch updates and payment reminders.</p>
            </div>
            <Controller
              control={form.control}
              name="retailer_notifications_enabled"
              render={({ field }) => <Switch id="np-enabled" checked={field.value} onCheckedChange={field.onChange} disabled={!editable} />}
            />
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="np-qs" label="Quiet hours start" optional error={e.quiet_hours_start?.message}>
              <Input {...fieldA11y("np-qs", e.quiet_hours_start?.message)} type="time" disabled={!editable} {...form.register("quiet_hours_start")} />
            </Field>
            <Field id="np-qe" label="Quiet hours end" optional error={e.quiet_hours_end?.message}>
              <Input {...fieldA11y("np-qe", e.quiet_hours_end?.message)} type="time" disabled={!editable} {...form.register("quiet_hours_end")} />
            </Field>
          </div>

          <p className="text-sm font-semibold">Staff reminders</p>
          <div className="grid gap-4 sm:grid-cols-3">
            {num("approval_reminder_minutes", "Approval pending (min)", "Empty = off")}
            {num("processing_reminder_hours", "Order not dispatched (h)", "Empty = off")}
            {num("exception_followup_minutes", "Stock exception (min)", "Empty = off")}
          </div>

          <p className="text-sm font-semibold">Payment terms</p>
          <div className="grid gap-4 sm:grid-cols-2">
            {num("payment_terms_days", "Credit period (days)", "Empty = no due dates or overdue tracking")}
            {num("payment_reminder_days_before", "Remind before due (days)")}
            {num("overdue_reminder_interval_days", "Overdue reminder every (days)")}
            {num("overdue_reminder_max", "Max overdue reminders")}
          </div>

          {editable ? (
            <Button type="submit" className="justify-self-start" disabled={save.isPending || !form.formState.isDirty}>
              {save.isPending ? "Saving…" : "Save preferences"}
            </Button>
          ) : (
            <p className="text-xs text-muted-foreground">Only the owner can change these settings.</p>
          )}
        </form>
      )}
    </Panel>
  )
}
