"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { AlertTriangleIcon, InfoIcon } from "lucide-react"
import Link from "next/link"
import { useState } from "react"
import { toast } from "sonner"

import { ConfirmDialog } from "@/components/common/confirm-dialog"
import { ErrorState } from "@/components/common/error-state"
import { TableSkeleton } from "@/components/common/loading-skeleton"
import { KeyValue } from "@/components/common/panel"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet"
import { useRetailers } from "@/hooks/use-lookups"
import { approvalsApi } from "@/lib/api/approvals"
import { ApiError, errorMessage } from "@/lib/api/client"
import { qk } from "@/lib/api/keys"
import { ordersApi } from "@/lib/api/orders"
import type { OrderStatus } from "@/lib/api/types"
import { formatDateTime, formatINR, formatQty, humanize } from "@/lib/format"
import { CANCELLABLE, CONFIRMABLE, MANUAL_NEXT } from "@/lib/order-rules"

type Pending =
  | { kind: "confirm" }
  | { kind: "cancel" }
  | { kind: "status"; to: OrderStatus }
  | { kind: "request-approval"; message: string }
  | { kind: "override"; message: string }
  | { kind: "decide"; approvalId: string; approve: boolean }
  | null

const STATUS_VERB: Partial<Record<OrderStatus, string>> = {
  NEEDS_CLARIFICATION: "Mark as needs clarification",
  RECEIVED: "Move back to received",
  PROCESSING: "Start processing",
  DISPATCHED: "Mark dispatched",
  DELIVERED: "Mark delivered",
}

export function OrderDrawer({ orderId, onClose }: { orderId: string | null; onClose: () => void }) {
  const can = useCan()
  const qc = useQueryClient()
  const retailers = useRetailers()
  const [pending, setPending] = useState<Pending>(null)
  const [blocker, setBlocker] = useState<ApiError | null>(null)

  const order = useQuery({ queryKey: qk.order(orderId ?? ""), queryFn: () => ordersApi.get(orderId!), enabled: !!orderId })
  const approvals = useQuery({
    queryKey: ["approvals", "order", orderId],
    queryFn: () => approvalsApi.forOrder(orderId!),
    enabled: !!orderId,
  })

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: qk.orders })
    qc.invalidateQueries({ queryKey: qk.approvals })
    qc.invalidateQueries({ queryKey: ["analytics"] })
    qc.invalidateQueries({ queryKey: qk.inventory })
    qc.invalidateQueries({ queryKey: ["approvals", "order", orderId] })
  }

  const mutation = useMutation({
    meta: { silentError: true },
    mutationFn: async ({ action, reason }: { action: NonNullable<Pending>; reason: string }) => {
      const id = orderId!
      switch (action.kind) {
        case "confirm":
          return ordersApi.confirm(id)
        case "cancel":
          return ordersApi.cancel(id, reason)
        case "status":
          return ordersApi.changeStatus(id, action.to)
        case "request-approval":
          return ordersApi.requestApproval(id, reason)
        case "override": {
          const approval = await ordersApi.requestApproval(id, reason || "Approved by owner over credit limit")
          return approvalsApi.approve(approval.id)
        }
        case "decide":
          return action.approve ? approvalsApi.approve(action.approvalId) : approvalsApi.reject(action.approvalId)
      }
    },
    onSuccess: (_d, { action }) => {
      const msg =
        action.kind === "confirm"
          ? "Order confirmed. Stock reserved and credit recorded."
          : action.kind === "cancel"
            ? "Order cancelled."
            : action.kind === "status"
              ? `Order moved to ${humanize(action.to)}.`
              : action.kind === "request-approval"
                ? "Approval requested. The owner will be notified."
                : action.kind === "override" || action.approve
                  ? "Approved. The order is confirmed."
                  : "Rejected."
      toast.success(msg)
      setPending(null)
      setBlocker(null)
      invalidate()
    },
    onError: (err, { action }) => {
      setPending(null)
      if (err instanceof ApiError && action.kind === "confirm" && err.status === 409) {
        // An owner can approve an order over the credit limit directly, without a separate request.
        if (err.code === "CREDIT_LIMIT_EXCEEDED" && can(PERM.approvalsDecide) && can(PERM.approvalsRequest)) {
          setPending({ kind: "override", message: err.message })
          return
        }
        setBlocker(err)
        invalidate()
        return
      }
      toast.error(errorMessage(err))
      if (err instanceof ApiError && err.status === 409) invalidate()
    },
  })

  const d = order.data
  const retailer = d ? retailers.byId.get(d.retailer_id) : undefined
  const pendingApproval = approvals.data?.find((a) => a.status === "PENDING")
  const canWrite = can(PERM.ordersWrite)
  const nextStatuses = d ? (MANUAL_NEXT[d.status] ?? []) : []

  return (
    <Sheet
      open={!!orderId}
      onOpenChange={(o) => {
        if (!o) {
          setBlocker(null)
          onClose()
        }
      }}
    >
      <SheetContent className="w-full gap-0 overflow-y-auto sm:max-w-xl">
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2">
            {d ? d.order_number : "Order"}
            {d ? <StatusBadge status={d.status} /> : null}
          </SheetTitle>
          <SheetDescription>
            {d ? (
              <>
                {retailer ? (
                  <Link href={`/dashboard/retailers?id=${retailer.id}`} className="font-medium text-foreground hover:underline">
                    {retailer.name}
                  </Link>
                ) : (
                  "Retailer"
                )}{" "}
                · placed {formatDateTime(d.created_at)}
              </>
            ) : (
              "Loading order…"
            )}
          </SheetDescription>
        </SheetHeader>

        {order.isLoading ? (
          <TableSkeleton rows={5} columns={3} />
        ) : order.error ? (
          <ErrorState error={order.error} onRetry={() => order.refetch()} />
        ) : d ? (
          <div className="space-y-5 p-4">
            {blocker ? <ConfirmBlocker error={blocker} canRequest={can(PERM.approvalsRequest)} onRequest={() => setPending({ kind: "request-approval", message: blocker.message })} /> : null}

            {d.status === "PENDING_APPROVAL" ? (
              <div className="rounded-md border border-[#f0dfba] bg-[#fbf3e4] p-3 text-sm">
                <p className="flex items-center gap-2 font-medium text-[#8f6516]">
                  <AlertTriangleIcon className="size-4" /> Waiting for owner approval
                </p>
                {pendingApproval ? <p className="mt-1 text-[#6f5014]">Reason: {pendingApproval.reason}</p> : null}
                {pendingApproval && can(PERM.approvalsDecide) ? (
                  <div className="mt-3 flex gap-2">
                    <Button size="sm" onClick={() => setPending({ kind: "decide", approvalId: pendingApproval.id, approve: true })}>
                      Approve
                    </Button>
                    <Button size="sm" variant="destructive" onClick={() => setPending({ kind: "decide", approvalId: pendingApproval.id, approve: false })}>
                      Reject
                    </Button>
                  </div>
                ) : (
                  <p className="mt-1 text-xs text-[#6f5014]">Only the owner can approve or reject. It can’t be cancelled while approval is pending.</p>
                )}
              </div>
            ) : null}

            <section>
              <h3 className="mb-2 text-sm font-semibold">Items</h3>
              {d.items.length === 0 ? (
                <p className="rounded-md border border-dashed p-4 text-center text-sm text-muted-foreground">This order has no items.</p>
              ) : (
                <div className="overflow-hidden rounded-md border">
                  <table className="w-full text-sm">
                    <thead className="bg-muted/50 text-xs text-muted-foreground">
                      <tr>
                        <th className="px-3 py-2 text-left font-medium">Product</th>
                        <th className="px-3 py-2 text-right font-medium">Qty</th>
                        <th className="px-3 py-2 text-right font-medium">Price</th>
                        <th className="px-3 py-2 text-right font-medium">Subtotal</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y">
                      {d.items.map((it) => (
                        <tr key={it.id}>
                          <td className="px-3 py-2">{it.product_name_snapshot}</td>
                          <td className="tabular px-3 py-2 text-right">{formatQty(it.quantity)}</td>
                          <td className="tabular px-3 py-2 text-right">{formatINR(it.unit_price)}</td>
                          <td className="tabular px-3 py-2 text-right">{formatINR(it.subtotal)}</td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot className="border-t bg-muted/30">
                      <tr>
                        <td colSpan={3} className="px-3 py-2 text-right font-medium">
                          Order total
                        </td>
                        <td className="tabular px-3 py-2 text-right font-semibold">{formatINR(d.total_amount)}</td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
              )}
            </section>

            <dl className="divide-y rounded-md border px-3">
              <KeyValue label="Last updated">{formatDateTime(d.updated_at)}</KeyValue>
              <KeyValue label="Retailer phone">{retailer?.phone ?? "—"}</KeyValue>
              <KeyValue label="Notes">{d.notes || "—"}</KeyValue>
            </dl>

            {approvals.data && approvals.data.length > 0 ? (
              <section>
                <h3 className="mb-2 text-sm font-semibold">Approval history</h3>
                <ul className="divide-y rounded-md border text-sm">
                  {approvals.data.map((a) => (
                    <li key={a.id} className="flex items-start justify-between gap-3 px-3 py-2">
                      <span className="min-w-0">{a.reason}</span>
                      <span className="flex shrink-0 items-center gap-2">
                        <StatusBadge status={a.status} />
                        <span className="text-xs text-muted-foreground">{formatDateTime(a.updated_at)}</span>
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}

            {canWrite ? (
              <section className="flex flex-wrap gap-2 border-t pt-4">
                {CONFIRMABLE.includes(d.status) ? (
                  <Button onClick={() => setPending({ kind: "confirm" })} disabled={d.items.length === 0}>
                    Confirm order
                  </Button>
                ) : null}
                {nextStatuses.map((s) => (
                  <Button key={s} variant="outline" onClick={() => setPending({ kind: "status", to: s })}>
                    {STATUS_VERB[s] ?? humanize(s)}
                  </Button>
                ))}
                {CANCELLABLE.includes(d.status) ? (
                  <Button variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setPending({ kind: "cancel" })}>
                    Cancel order
                  </Button>
                ) : null}
                {!CONFIRMABLE.includes(d.status) && nextStatuses.length === 0 && !CANCELLABLE.includes(d.status) ? (
                  <p className="flex items-center gap-2 text-sm text-muted-foreground">
                    <InfoIcon className="size-4" />
                    {d.status === "PENDING_APPROVAL" ? "Decided through approvals." : "This order is closed; no further changes are allowed."}
                  </p>
                ) : null}
              </section>
            ) : (
              <p className="border-t pt-4 text-sm text-muted-foreground">You have read-only access to orders.</p>
            )}
          </div>
        ) : null}

        <ConfirmDialog
          open={pending !== null}
          onOpenChange={(o) => !o && setPending(null)}
          pending={mutation.isPending}
          {...dialogProps(pending, d?.order_number)}
          onConfirm={(reason) => pending && mutation.mutate({ action: pending, reason })}
        />
      </SheetContent>
    </Sheet>
  )
}

function ConfirmBlocker({ error, canRequest, onRequest }: { error: ApiError; canRequest: boolean; onRequest: () => void }) {
  const credit = error.code === "CREDIT_LIMIT_EXCEEDED"
  return (
    <div role="alert" className="rounded-md border border-[#f1d0d0] bg-[#faeaea] p-3 text-sm text-[#7d2c2c]">
      <p className="flex items-center gap-2 font-medium">
        <AlertTriangleIcon className="size-4" /> Couldn’t confirm: {humanize(error.code)}
      </p>
      <p className="mt-1">{error.message}</p>
      {credit ? (
        canRequest ? (
          <Button size="sm" variant="outline" className="mt-3 bg-card" onClick={onRequest}>
            Request owner approval
          </Button>
        ) : (
          <p className="mt-1 text-xs">Your role can’t request approval.</p>
        )
      ) : null}
    </div>
  )
}

function dialogProps(p: Pending, orderNumber?: string) {
  const no = orderNumber ?? "this order"
  switch (p?.kind) {
    case "confirm":
      return {
        title: `Confirm ${no}?`,
        description: "Stock will be reserved and the order amount added to the retailer’s credit. The server re-checks stock and credit limit.",
        confirmLabel: "Confirm order",
      }
    case "cancel":
      return {
        title: `Cancel ${no}?`,
        description: "Reserved stock is released and any credit entry is reversed. This cannot be undone.",
        confirmLabel: "Cancel order",
        destructive: true,
        reason: { label: "Reason", placeholder: "e.g. Retailer asked to cancel" },
      }
    case "status":
      return {
        title: `${STATUS_VERB[p.to] ?? humanize(p.to)}?`,
        description: `${no} will move to ${humanize(p.to)}.`,
        confirmLabel: "Update status",
      }
    case "request-approval":
      return {
        title: "Request owner approval",
        description: p.message,
        confirmLabel: "Request approval",
        reason: { label: "Reason for the owner", required: true, placeholder: "e.g. Regular customer, payment expected Friday" },
      }
    case "override":
      return {
        title: `${no} is over the credit limit`,
        description: "Approve it anyway? The order is confirmed, stock is reserved and the amount is added to the retailer’s credit.",
        confirmLabel: "Approve and confirm",
        reason: { label: "Note", placeholder: "e.g. Regular customer, payment expected Friday" },
      }
    case "decide":
      return p.approve
        ? { title: `Approve ${no}?`, description: "The order will be confirmed even though it exceeds the credit limit.", confirmLabel: "Approve" }
        : { title: `Reject ${no}?`, description: "The order will be rejected. This cannot be undone.", confirmLabel: "Reject", destructive: true }
    default:
      return { title: "" }
  }
}
