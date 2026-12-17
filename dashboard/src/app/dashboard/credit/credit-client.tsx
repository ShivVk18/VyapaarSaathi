"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { IndianRupeeIcon, PlusIcon } from "lucide-react"
import { usePathname, useRouter, useSearchParams } from "next/navigation"
import { useMemo, useState } from "react"
import { Controller, useForm, useWatch } from "react-hook-form"
import { toast } from "sonner"
import { z } from "zod"

import { TrendChart } from "@/components/charts/charts"
import { DataTable, Pager } from "@/components/common/data-table"
import { EmptyState } from "@/components/common/empty-state"
import { ErrorState } from "@/components/common/error-state"
import { FilterSelect } from "@/components/common/filter-bar"
import { Field, fieldA11y, FormDialog } from "@/components/common/form-dialog"
import { CardSkeleton, TableSkeleton } from "@/components/common/loading-skeleton"
import { PageHeader } from "@/components/common/page-header"
import { KeyValue, Panel } from "@/components/common/panel"
import { SearchInput } from "@/components/common/search-input"
import { StatCard } from "@/components/common/stat-card"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { useRetailers } from "@/hooks/use-lookups"
import { analyticsApi } from "@/lib/api/analytics"
import { getAll } from "@/lib/api/client"
import { creditApi } from "@/lib/api/credit"
import { qk } from "@/lib/api/keys"
import { retailersApi } from "@/lib/api/retailers"
import type { CreditRow, LedgerEntry } from "@/lib/api/types"
import { daysAgo, formatDate, formatDateTime, formatINR, formatPct, formatPeriod, isoDate } from "@/lib/format"

const PAGE_SIZE = 25

export function CreditClient() {
  const router = useRouter()
  const pathname = usePathname()
  const params = useSearchParams()
  const can = useCan()
  const retailers = useRetailers()
  const [page, setPage] = useState(0)
  const [search, setSearch] = useState("")
  const selected = params.get("retailer")
  const open = (id: string | null) => router.replace(id ? `${pathname}?retailer=${id}` : pathname, { scroll: false })

  const range = { start_date: daysAgo(89), end_date: isoDate(new Date()), group_by: "week" as const }
  const credit = useQuery({
    queryKey: qk.analytics("credit", { ...range, page }),
    queryFn: () => analyticsApi.credit({ ...range, skip: page * PAGE_SIZE, limit: PAGE_SIZE, top: 10 }),
    placeholderData: keepPreviousData,
    enabled: can(PERM.creditRead),
  })

  const searchResults = useMemo(() => {
    const n = search.trim().toLowerCase()
    if (n.length < 2) return []
    const digits = n.replace(/\D/g, "")
    return (retailers.rows ?? []).filter((r) => r.name.toLowerCase().includes(n) || (digits.length >= 3 && r.phone.includes(digits))).slice(0, 8)
  }, [search, retailers.rows])

  if (!can(PERM.creditRead)) {
    return (
      <div className="space-y-4">
        <PageHeader title="Credit & Payments" />
        <Panel>
          <EmptyState icon={IndianRupeeIcon} title="Credit is visible to the owner" description="Ask the account owner if you need balances or to record payments." />
        </Panel>
      </div>
    )
  }

  const c = credit.data
  return (
    <div className="space-y-4">
      <PageHeader title="Credit & Payments" description={c ? `Balances from the credit ledger as of ${formatDateTime(c.as_of)}.` : "Balances from the credit ledger."} />

      {credit.error ? (
        <Panel>
          <ErrorState error={credit.error} onRetry={() => credit.refetch()} />
        </Panel>
      ) : (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <StatCard label="Total outstanding" loading={credit.isLoading} value={c ? formatINR(c.total_outstanding) : "—"} hint={c ? `${c.retailers_with_balance} retailers owe` : undefined} />
          <StatCard label="Over credit limit" loading={credit.isLoading} value={c?.exceeding_limit.count ?? "—"} tone={c && c.exceeding_limit.count > 0 ? "danger" : "default"} hint="Retailers above their limit" />
          <StatCard
            label={`Near limit (≥${c?.approaching_limit.threshold_pct ?? 80}%)`}
            loading={credit.isLoading}
            value={c?.approaching_limit.count ?? "—"}
            tone={c && c.approaching_limit.count > 0 ? "warning" : "default"}
          />
          <StatCard
            label="Overdue"
            loading={credit.isLoading}
            value={c ? (c.overdue.available ? formatINR(c.overdue.total) : "Not set up") : "—"}
            hint={c ? (c.overdue.available ? `${c.overdue.count} retailers · ${c.overdue.payment_terms_days}-day terms` : "Set payment terms in Settings") : undefined}
            tone={c?.overdue.available && Number(c.overdue.total) > 0 ? "danger" : "default"}
          />
        </div>
      )}

      <div className="flex flex-wrap items-end gap-3">
        <div className="relative">
          <SearchInput label="Find a retailer’s ledger" placeholder="Find retailer by name or phone" value={search} onChange={setSearch} className="sm:w-80" />
          {searchResults.length > 0 ? (
            <ul className="absolute top-full right-0 left-0 z-20 mt-1 divide-y overflow-hidden rounded-md border bg-popover shadow-md">
              {searchResults.map((r) => (
                <li key={r.id}>
                  <button
                    type="button"
                    className="flex w-full justify-between gap-2 px-3 py-2 text-left text-sm hover:bg-muted"
                    onClick={() => {
                      setSearch("")
                      open(r.id)
                    }}
                  >
                    <span className="truncate">{r.name}</span>
                    <span className="text-xs text-muted-foreground">{r.phone}</span>
                  </button>
                </li>
              ))}
            </ul>
          ) : search.trim().length >= 2 && !retailers.isLoading ? (
            <p className="absolute top-full mt-1 rounded-md border bg-popover px-3 py-2 text-sm text-muted-foreground shadow-md">No retailer matches.</p>
          ) : null}
        </div>
      </div>

      <div className="grid gap-4 xl:grid-cols-3">
        <Panel className="xl:col-span-2" title="Credit exposure" description={c ? `${c.exposure.total} retailers with a non-zero balance, highest first` : undefined}>
          <DataTable
            caption="Credit exposure by retailer"
            rows={c?.exposure.items}
            rowKey={(r) => r.retailer_id}
            loading={credit.isLoading}
            onRowClick={(r) => open(r.retailer_id)}
            selectedKey={selected}
            empty={<EmptyState icon={IndianRupeeIcon} title="No outstanding credit" description="Confirmed orders on credit and payments will appear here." />}
            columns={[
              { key: "name", header: "Retailer", cell: (r) => <span className="font-medium">{r.name}</span>, className: "max-w-52 truncate" },
              { key: "bal", header: "Balance", align: "right", cell: (r) => <Balance row={r} /> },
              { key: "lim", header: "Limit", align: "right", cell: (r) => formatINR(r.credit_limit), hideBelow: "sm" },
              { key: "util", header: "Used", align: "right", cell: (r) => <Utilization pct={r.utilization_pct} />, hideBelow: "md" },
              { key: "pay", header: "Last payment", cell: (r) => formatDate(r.last_payment_at), hideBelow: "lg" },
            ]}
          />
          {c ? <Pager page={page} pageSize={PAGE_SIZE} hasMore={(page + 1) * PAGE_SIZE < c.exposure.total} count={c.exposure.items.length} onPage={setPage} disabled={credit.isFetching} /> : null}
        </Panel>

        <div className="space-y-4">
          <Panel title="Over credit limit">
            {credit.isLoading ? (
              <TableSkeleton rows={4} columns={2} />
            ) : !c?.exceeding_limit.retailers.length ? (
              <p className="px-4 py-6 text-center text-sm text-muted-foreground">No retailer is over their limit.</p>
            ) : (
              <ul className="divide-y">
                {c.exceeding_limit.retailers.map((r) => (
                  <li key={r.retailer_id}>
                    <button type="button" onClick={() => open(r.retailer_id)} className="flex w-full items-center justify-between gap-2 px-4 py-2 text-left text-sm hover:bg-muted/50">
                      <span className="truncate">{r.name}</span>
                      <span className="tabular shrink-0 text-destructive">
                        {formatINR(r.balance)} / {formatINR(r.credit_limit, { compact: true })}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
          <Panel title="Outstanding balance trend" description="Closing balance by week, last 90 days" bodyClassName="p-3">
            {credit.isLoading ? (
              <CardSkeleton height={180} />
            ) : (
              <TrendChart
                height={180}
                data={(c?.trend ?? []).map((t) => ({ period: t.period_start, balance: Number(t.closing_balance) }))}
                xKey="period"
                xFormat={(v) => formatPeriod(v, "week")}
                yFormat={(v) => formatINR(v, { compact: true })}
                series={[{ key: "balance", label: "Outstanding", format: (v) => formatINR(v) }]}
              />
            )}
          </Panel>
        </div>
      </div>

      <LedgerDrawer retailerId={selected} name={selected ? retailers.byId.get(selected)?.name : undefined} onClose={() => open(null)} />
    </div>
  )
}

function Balance({ row }: { row: CreditRow }) {
  const over = row.utilization_pct !== null && Number(row.utilization_pct) > 100
  return <span className={over ? "font-medium text-destructive" : undefined}>{formatINR(row.balance)}</span>
}

function Utilization({ pct }: { pct: string | null }) {
  if (pct === null) return <span className="text-muted-foreground">No limit</span>
  const n = Number(pct)
  return <span className={n > 100 ? "text-destructive" : n >= 80 ? "text-warning" : undefined}>{formatPct(pct, 0)}</span>
}

const TX_LABEL: Record<string, string> = { CREDIT: "Order on credit", PAYMENT: "Payment", ADJUSTMENT: "Adjustment" }

function LedgerDrawer({ retailerId, name, onClose }: { retailerId: string | null; name?: string; onClose: () => void }) {
  const can = useCan()
  const [recording, setRecording] = useState(false)
  const [type, setType] = useState("")
  const enabled = !!retailerId
  const balance = useQuery({ queryKey: [...qk.credit, "balance", retailerId], queryFn: () => retailersApi.balance(retailerId!), enabled })
  const ledger = useQuery({
    queryKey: [...qk.credit, "ledger", retailerId],
    // The API lists oldest first; show newest first.
    queryFn: async ({ signal }) => {
      const res = await getAll<LedgerEntry>(`/credit-ledger/retailer/${retailerId}`, {}, signal, 100, 3000)
      return { rows: [...res.rows].reverse(), truncated: res.truncated }
    },
    enabled,
  })
  const rows = (ledger.data?.rows ?? []).filter((e) => !type || e.transaction_type === type)

  return (
    <Sheet open={enabled} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full gap-0 overflow-y-auto sm:max-w-xl">
        <SheetHeader className="border-b">
          <SheetTitle>{name ?? "Retailer"} · ledger</SheetTitle>
          <SheetDescription>Every credit, payment and adjustment. The balance is computed by the server.</SheetDescription>
        </SheetHeader>
        <div className="space-y-4 p-4">
          {balance.isLoading ? (
            <TableSkeleton rows={3} columns={2} />
          ) : balance.error ? (
            <ErrorState error={balance.error} onRetry={() => balance.refetch()} />
          ) : balance.data ? (
            <dl className="divide-y rounded-md border px-3">
              <KeyValue label="Outstanding balance">
                <span className={Number(balance.data.available_credit) < 0 ? "text-destructive" : undefined}>{formatINR(balance.data.outstanding_balance)}</span>
              </KeyValue>
              <KeyValue label="Credit limit">{formatINR(balance.data.credit_limit)}</KeyValue>
              <KeyValue label="Available credit">{formatINR(balance.data.available_credit)}</KeyValue>
            </dl>
          ) : null}

          <div className="flex flex-wrap items-end justify-between gap-2">
            <FilterSelect
              label="Type"
              value={type}
              onChange={setType}
              allLabel="All entries"
              options={[
                { value: "CREDIT", label: "Orders on credit" },
                { value: "PAYMENT", label: "Payments" },
                { value: "ADJUSTMENT", label: "Adjustments" },
              ]}
            />
            {can(PERM.creditWrite) ? (
              <Button onClick={() => setRecording(true)}>
                <PlusIcon /> Record payment
              </Button>
            ) : null}
          </div>

          {ledger.isLoading ? (
            <TableSkeleton rows={6} columns={3} />
          ) : ledger.error ? (
            <ErrorState error={ledger.error} onRetry={() => ledger.refetch()} />
          ) : rows.length === 0 ? (
            <p className="rounded-md border border-dashed p-6 text-center text-sm text-muted-foreground">No ledger entries{type ? " of this type" : ""}.</p>
          ) : (
            <ul className="divide-y rounded-md border">
              {rows.map((e) => (
                <li key={e.id} className="flex items-start justify-between gap-3 px-3 py-2.5 text-sm">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <StatusBadge status={e.transaction_type} label={TX_LABEL[e.transaction_type]} />
                      <span className="text-xs text-muted-foreground">{formatDateTime(e.created_at)}</span>
                    </div>
                    <p className="mt-0.5 truncate text-xs text-muted-foreground" title={e.description}>
                      {e.description}
                    </p>
                  </div>
                  <span className={`tabular shrink-0 font-medium ${e.transaction_type === "PAYMENT" ? "text-success" : ""}`}>
                    {e.transaction_type === "PAYMENT" ? "− " : ""}
                    {formatINR(e.amount)}
                  </span>
                </li>
              ))}
            </ul>
          )}
          {ledger.data?.truncated ? <p className="text-xs text-warning">Only the latest 3,000 entries are loaded.</p> : null}
        </div>
        {retailerId ? <RecordPaymentDialog open={recording} onOpenChange={setRecording} retailerId={retailerId} name={name} /> : null}
      </SheetContent>
    </Sheet>
  )
}

const paymentSchema = z.object({
  transaction_type: z.enum(["PAYMENT", "ADJUSTMENT"]),
  amount: z.string().trim().min(1, "Amount is required"),
  description: z.string().trim().min(3, "Add a short note, e.g. UPI ref or cheque no.").max(255),
}).superRefine((v, ctx) => {
  const ok = v.transaction_type === "PAYMENT" ? /^\d{1,12}(\.\d{1,2})?$/.test(v.amount) && Number(v.amount) > 0 : /^-?\d{1,12}(\.\d{1,2})?$/.test(v.amount) && Number(v.amount) !== 0
  if (!ok)
    ctx.addIssue({
      code: "custom",
      path: ["amount"],
      message: v.transaction_type === "PAYMENT" ? "Enter a positive amount with up to 2 decimals" : "Enter a non-zero amount; negative reduces what they owe",
    })
})
type PaymentValues = z.infer<typeof paymentSchema>

function RecordPaymentDialog({ open, onOpenChange, retailerId, name }: { open: boolean; onOpenChange: (o: boolean) => void; retailerId: string; name?: string }) {
  const qc = useQueryClient()
  const form = useForm<PaymentValues>({ resolver: zodResolver(paymentSchema), defaultValues: { transaction_type: "PAYMENT", amount: "", description: "" } })
  const type = useWatch({ control: form.control, name: "transaction_type" })
  const save = useMutation({
    mutationFn: (v: PaymentValues) => creditApi.record({ retailer_id: retailerId, ...v }),
    onSuccess: (_e, v) => {
      toast.success(v.transaction_type === "PAYMENT" ? `Payment of ${formatINR(v.amount)} recorded.` : "Adjustment recorded.")
      qc.invalidateQueries({ queryKey: qk.credit })
      qc.invalidateQueries({ queryKey: ["analytics"] })
      form.reset()
      onOpenChange(false)
    },
  })
  const e = form.formState.errors
  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title={`Record for ${name ?? "retailer"}`}
      description="Entries are permanent. To correct a mistake, record an opposite adjustment."
      submitLabel="Record"
      pending={save.isPending}
      onSubmit={form.handleSubmit((v) => save.mutate(v))}
    >
      <Field id="tx-type" label="Type">
        <Controller
          control={form.control}
          name="transaction_type"
          render={({ field }) => (
            <Select value={field.value} onValueChange={field.onChange}>
              <SelectTrigger id="tx-type" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="PAYMENT">Payment received</SelectItem>
                <SelectItem value="ADJUSTMENT">Adjustment</SelectItem>
              </SelectContent>
            </Select>
          )}
        />
      </Field>
      <Field id="tx-amount" label="Amount (₹)" error={e.amount?.message} hint={type === "ADJUSTMENT" ? "Positive increases what they owe; negative reduces it." : undefined}>
        <Input {...fieldA11y("tx-amount", e.amount?.message)} inputMode="decimal" {...form.register("amount")} />
      </Field>
      <Field id="tx-desc" label="Note" error={e.description?.message}>
        <Input {...fieldA11y("tx-desc", e.description?.message)} placeholder="e.g. UPI 4512…, cash collected by Ramesh" {...form.register("description")} />
      </Field>
    </FormDialog>
  )
}

