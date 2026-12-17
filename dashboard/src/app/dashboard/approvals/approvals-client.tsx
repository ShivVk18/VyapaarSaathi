"use client"

import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query"
import { AlertTriangleIcon, CheckCircle2Icon } from "lucide-react"
import Link from "next/link"
import { useMemo, useState } from "react"
import { toast } from "sonner"

import { ConfirmDialog } from "@/components/common/confirm-dialog"
import { DataTable, Pager } from "@/components/common/data-table"
import { EmptyState } from "@/components/common/empty-state"
import { ErrorState } from "@/components/common/error-state"
import { TableSkeleton } from "@/components/common/loading-skeleton"
import { PageHeader } from "@/components/common/page-header"
import { KeyValue, Panel } from "@/components/common/panel"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { useRetailers } from "@/hooks/use-lookups"
import { approvalsApi } from "@/lib/api/approvals"
import { inventoryApi } from "@/lib/api/inventory"
import { qk } from "@/lib/api/keys"
import { ordersApi } from "@/lib/api/orders"
import { retailersApi } from "@/lib/api/retailers"
import type { Approval, ApprovalStatus } from "@/lib/api/types"
import { formatDateTime, formatINR, formatQty, relativeTime } from "@/lib/format"

const PAGE_SIZE = 25

export function ApprovalsClient() {
  const retailers = useRetailers()
  const [tab, setTab] = useState<ApprovalStatus | "ALL">("PENDING")
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState<Approval | null>(null)

  const list = useQuery({
    queryKey: [...qk.approvals, "list", tab, page],
    queryFn: ({ signal }) => approvalsApi.list(page, PAGE_SIZE, tab === "ALL" ? undefined : tab, signal),
    placeholderData: keepPreviousData,
  })
  // Approvals reference orders by id; fetch the orders on this page for number, retailer and total.
  const orderQueries = useQueries({
    queries: (list.data?.rows ?? []).map((a) => ({ queryKey: qk.order(a.order_id), queryFn: () => ordersApi.get(a.order_id), staleTime: 30_000 })),
  })
  const orders = useMemo(() => new Map(orderQueries.filter((q) => q.data).map((q) => [q.data!.id, q.data!])), [orderQueries])

  return (
    <div className="space-y-4">
      <PageHeader title="Approvals" description="Orders that exceed a retailer’s credit limit wait here for the owner’s decision. Oldest first." />
      <Tabs
        value={tab}
        onValueChange={(v) => {
          setTab(v as ApprovalStatus | "ALL")
          setPage(0)
        }}
      >
        <TabsList>
          <TabsTrigger value="PENDING">Pending</TabsTrigger>
          <TabsTrigger value="APPROVED">Approved</TabsTrigger>
          <TabsTrigger value="REJECTED">Rejected</TabsTrigger>
          <TabsTrigger value="ALL">All</TabsTrigger>
        </TabsList>
      </Tabs>
      <Panel>
        <DataTable
          caption="Approvals"
          rows={list.data?.rows}
          rowKey={(r) => r.id}
          loading={list.isLoading}
          error={list.error}
          onRetry={() => list.refetch()}
          onRowClick={setSelected}
          selectedKey={selected?.id}
          empty={
            <EmptyState
              icon={CheckCircle2Icon}
              title={tab === "PENDING" ? "No approvals waiting" : "No approvals here"}
              description={tab === "PENDING" ? "When an order exceeds a retailer’s credit limit, it appears here." : undefined}
            />
          }
          columns={[
            { key: "order", header: "Order", cell: (r) => <span className="font-medium">{orders.get(r.order_id)?.order_number ?? "…"}</span> },
            {
              key: "retailer",
              header: "Retailer",
              cell: (r) => {
                const o = orders.get(r.order_id)
                return o ? (retailers.byId.get(o.retailer_id)?.name ?? "—") : "…"
              },
              className: "max-w-48 truncate",
            },
            { key: "reason", header: "Reason", cell: (r) => <span className="text-muted-foreground">{r.reason}</span>, className: "max-w-72 truncate", hideBelow: "md" },
            { key: "status", header: "Status", cell: (r) => <StatusBadge status={r.status} /> },
            { key: "when", header: "Requested", cell: (r) => relativeTime(r.created_at), hideBelow: "sm" },
            { key: "total", header: "Order total", align: "right", cell: (r) => (orders.get(r.order_id) ? formatINR(orders.get(r.order_id)!.total_amount) : "…") },
          ]}
        />
        {!list.isLoading && !list.error ? <Pager page={page} pageSize={PAGE_SIZE} hasMore={list.data?.hasMore ?? false} count={list.data?.rows.length ?? 0} onPage={setPage} disabled={list.isFetching} /> : null}
      </Panel>
      <ApprovalDrawer approval={selected} onClose={() => setSelected(null)} />
    </div>
  )
}

function ApprovalDrawer({ approval, onClose }: { approval: Approval | null; onClose: () => void }) {
  const can = useCan()
  const qc = useQueryClient()
  const retailers = useRetailers()
  const [decision, setDecision] = useState<"approve" | "reject" | null>(null)
  const open = !!approval

  const order = useQuery({ queryKey: qk.order(approval?.order_id ?? ""), queryFn: () => ordersApi.get(approval!.order_id), enabled: open })
  const retailerId = order.data?.retailer_id
  const balance = useQuery({
    queryKey: [...qk.credit, "balance", retailerId],
    queryFn: () => retailersApi.balance(retailerId!),
    enabled: !!retailerId && can(PERM.creditRead),
  })
  const stock = useQuery({ queryKey: qk.inventory, queryFn: ({ signal }) => inventoryApi.all(signal), enabled: open })
  const stockByProduct = useMemo(() => new Map((stock.data?.rows ?? []).map((i) => [i.product_id, i])), [stock.data])

  const decide = useMutation({
    mutationFn: (approve: boolean) => (approve ? approvalsApi.approve(approval!.id) : approvalsApi.reject(approval!.id)),
    onSuccess: (_d, approve) => {
      toast.success(approve ? "Approved. The order is confirmed." : "Order rejected.")
      setDecision(null)
      qc.invalidateQueries({ queryKey: qk.approvals })
      qc.invalidateQueries({ queryKey: qk.orders })
      qc.invalidateQueries({ queryKey: qk.credit })
      qc.invalidateQueries({ queryKey: qk.inventory })
      qc.invalidateQueries({ queryKey: ["analytics"] })
      onClose()
    },
    onError: () => setDecision(null),
  })

  const o = order.data
  const retailer = o ? retailers.byId.get(o.retailer_id) : undefined
  const overLimit = approval?.status === "PENDING" && balance.data ? Number(balance.data.available_credit) < Number(o?.total_amount ?? 0) : false

  return (
    <Sheet open={open} onOpenChange={(v) => !v && onClose()}>
      <SheetContent className="w-full gap-0 overflow-y-auto sm:max-w-xl">
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2">
            Approval {o ? `· ${o.order_number}` : ""}
            {approval ? <StatusBadge status={approval.status} /> : null}
          </SheetTitle>
          <SheetDescription>{approval ? `Requested ${formatDateTime(approval.created_at)}` : ""}</SheetDescription>
        </SheetHeader>
        {order.isLoading ? (
          <TableSkeleton rows={6} columns={3} />
        ) : order.error ? (
          <ErrorState error={order.error} onRetry={() => order.refetch()} />
        ) : o && approval ? (
          <div className="space-y-5 p-4">
            <div className="rounded-md border bg-muted/40 p-3 text-sm">
              <p className="text-xs font-medium text-muted-foreground uppercase">Reason</p>
              <p className="mt-1">{approval.reason}</p>
            </div>

            <section>
              <h3 className="mb-2 text-sm font-semibold">
                Retailer ·{" "}
                {retailer ? (
                  <Link className="text-primary hover:underline" href={`/dashboard/retailers?id=${retailer.id}`}>
                    {retailer.name}
                  </Link>
                ) : (
                  "—"
                )}
              </h3>
              {!can(PERM.creditRead) ? (
                <p className="text-sm text-muted-foreground">Credit details are visible to the owner.</p>
              ) : balance.isLoading ? (
                <TableSkeleton rows={3} columns={2} />
              ) : balance.data ? (
                <>
                  {overLimit ? (
                    <p className="mb-2 flex items-center gap-2 rounded-md border border-[#f1d0d0] bg-[#faeaea] px-3 py-2 text-sm text-[#a83c3c]">
                      <AlertTriangleIcon className="size-4 shrink-0" /> This order is larger than the retailer’s available credit.
                    </p>
                  ) : null}
                  <dl className="divide-y rounded-md border px-3">
                    <KeyValue label="Outstanding balance">{formatINR(balance.data.outstanding_balance)}</KeyValue>
                    <KeyValue label="Credit limit">{formatINR(balance.data.credit_limit)}</KeyValue>
                    <KeyValue label="Available credit">{formatINR(balance.data.available_credit)}</KeyValue>
                    <KeyValue label="This order">{formatINR(o.total_amount)}</KeyValue>
                  </dl>
                </>
              ) : null}
            </section>

            <section>
              <h3 className="mb-2 text-sm font-semibold">Items and current stock</h3>
              <div className="overflow-hidden rounded-md border">
                <table className="w-full text-sm">
                  <thead className="bg-muted/50 text-xs text-muted-foreground">
                    <tr>
                      <th className="px-3 py-2 text-left font-medium">Product</th>
                      <th className="px-3 py-2 text-right font-medium">Qty</th>
                      <th className="px-3 py-2 text-right font-medium">In stock</th>
                      <th className="px-3 py-2 text-right font-medium">Subtotal</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {o.items.map((it) => {
                      const inv = stockByProduct.get(it.product_id)
                      const short = inv && approval.status === "PENDING" && Number(inv.available_quantity) < Number(it.quantity)
                      return (
                        <tr key={it.id}>
                          <td className="px-3 py-2">{it.product_name_snapshot}</td>
                          <td className="tabular px-3 py-2 text-right">{formatQty(it.quantity)}</td>
                          <td className={`tabular px-3 py-2 text-right ${short ? "font-medium text-destructive" : "text-muted-foreground"}`}>
                            {inv ? formatQty(inv.available_quantity) : "untracked"}
                          </td>
                          <td className="tabular px-3 py-2 text-right">{formatINR(it.subtotal)}</td>
                        </tr>
                      )
                    })}
                  </tbody>
                  <tfoot className="border-t bg-muted/30">
                    <tr>
                      <td colSpan={3} className="px-3 py-2 text-right font-medium">
                        Order total
                      </td>
                      <td className="tabular px-3 py-2 text-right font-semibold">{formatINR(o.total_amount)}</td>
                    </tr>
                  </tfoot>
                </table>
              </div>
              {approval.status === "PENDING" ? <p className="mt-1.5 text-xs text-muted-foreground">Approving confirms the order; the server re-checks stock at that moment.</p> : null}
            </section>

            {approval.status === "PENDING" ? (
              can(PERM.approvalsDecide) ? (
                <div className="flex gap-2 border-t pt-4">
                  <Button onClick={() => setDecision("approve")}>Approve order</Button>
                  <Button variant="destructive" onClick={() => setDecision("reject")}>
                    Reject
                  </Button>
                  <Button variant="ghost" asChild className="ml-auto">
                    <Link href={`/dashboard/orders?id=${o.id}`}>Open order</Link>
                  </Button>
                </div>
              ) : (
                <p className="border-t pt-4 text-sm text-muted-foreground">Only the owner can approve or reject.</p>
              )
            ) : (
              <p className="border-t pt-4 text-sm text-muted-foreground">Decided {formatDateTime(approval.updated_at)}.</p>
            )}
          </div>
        ) : null}
        <ConfirmDialog
          open={decision !== null}
          onOpenChange={(v) => !v && setDecision(null)}
          title={decision === "approve" ? `Approve ${o?.order_number}?` : `Reject ${o?.order_number}?`}
          description={
            decision === "approve"
              ? "The order is confirmed beyond the credit limit: stock is reserved and the amount is added to the retailer’s balance."
              : "The order is rejected and can’t be reopened."
          }
          confirmLabel={decision === "approve" ? "Approve" : "Reject"}
          destructive={decision === "reject"}
          pending={decide.isPending}
          onConfirm={() => decide.mutate(decision === "approve")}
        />
      </SheetContent>
    </Sheet>
  )
}
