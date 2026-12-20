"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useId, useState } from "react"
import { useForm } from "react-hook-form"
import { toast } from "sonner"
import { z } from "zod"

import { ConfirmDialog } from "@/components/common/confirm-dialog"
import { ErrorState } from "@/components/common/error-state"
import { Field, fieldA11y } from "@/components/common/form-dialog"
import { TableSkeleton } from "@/components/common/loading-skeleton"
import { KeyValue } from "@/components/common/panel"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan, useDistributor } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { qk } from "@/lib/api/keys"
import { whatsappApi } from "@/lib/api/onboarding"
import type { WhatsAppChannel, WhatsAppStatus } from "@/lib/api/types"
import { formatDate, relativeTime } from "@/lib/format"
import { indianPhone } from "@/lib/validation"

import { RetailerFormDialog } from "@/app/dashboard/retailers/retailer-form"

const LABEL: Record<WhatsAppStatus, string> = {
  NOT_CONNECTED: "Not connected",
  REQUESTED: "Waiting for administrator",
  CONNECTED: "Connected",
  DISABLED: "Disconnected",
}

const EXPLANATION: Record<WhatsAppStatus, string> = {
  NOT_CONNECTED: "Retailers can’t order on WhatsApp yet. Tell us which number they will write to.",
  REQUESTED: "Your request is saved, but the number is not connected yet. An administrator still has to link it to its Kipps.AI agent.",
  CONNECTED: "Messages to your WhatsApp number come to this account.",
  DISABLED: "Messages are neither received nor sent. You can ask for a new connection.",
}

const SENDING: Record<WhatsAppChannel["sending"], string> = {
  kipps: "Real WhatsApp messages",
  console: "Simulated (replies are only shown here)",
  none: "Off (replies are only stored here)",
}

const schema = z.object({ phone: indianPhone })

/** The distributor's WhatsApp connection, as the backend reports it. */
export function WhatsAppConnection() {
  const phoneId = useId()
  const can = useCan()
  const manage = can(PERM.distributorManage)
  const qc = useQueryClient()
  const distributor = useDistributor()
  const channel = useQuery({ queryKey: qk.whatsapp, queryFn: whatsappApi.get })
  const [confirming, setConfirming] = useState(false)
  const form = useForm<z.input<typeof schema>, unknown, z.output<typeof schema>>({
    resolver: zodResolver(schema),
    values: { phone: channel.data?.phone ?? distributor.data?.phone ?? "" },
    resetOptions: { keepDirtyValues: true },
  })

  const updated = (data: WhatsAppChannel) => {
    qc.setQueryData(qk.whatsapp, data)
    qc.invalidateQueries({ queryKey: qk.onboarding })
  }
  const request = useMutation({
    mutationFn: (v: { phone: string }) => whatsappApi.request(v.phone),
    onSuccess: (data) => {
      updated(data)
      toast.success("Request sent to the administrator.")
    },
  })
  const disconnect = useMutation({
    mutationFn: whatsappApi.disconnect,
    onSuccess: (data) => {
      updated(data)
      setConfirming(false)
    },
  })

  if (channel.isLoading) return <TableSkeleton rows={3} columns={2} />
  if (channel.error || !channel.data) return <ErrorState error={channel.error} onRetry={() => channel.refetch()} />
  const c = channel.data
  const error = form.formState.errors.phone?.message

  return (
    <div className="grid gap-4 p-4 text-sm">
      <div>
        <StatusBadge status={`WHATSAPP_${c.status}`} label={LABEL[c.status]} />
        <p className="mt-2 text-muted-foreground">{EXPLANATION[c.status]}</p>
      </div>
      <dl className="divide-y rounded-md border px-3">
        {c.phone ? <KeyValue label="WhatsApp number">{c.phone}</KeyValue> : null}
        {c.connected_at ? <KeyValue label="Connected on">{formatDate(c.connected_at)}</KeyValue> : null}
        {c.status === "CONNECTED" ? <KeyValue label="Last message">{c.last_message_at ? relativeTime(c.last_message_at) : "None yet"}</KeyValue> : null}
        <KeyValue label="Sending">{SENDING[c.sending]}</KeyValue>
      </dl>

      {!manage ? (
        <p className="text-xs text-muted-foreground">Only the owner can change the WhatsApp connection.</p>
      ) : c.status === "CONNECTED" ? (
        <Button variant="outline" className="justify-self-start" onClick={() => setConfirming(true)}>
          Disconnect
        </Button>
      ) : (
        <form onSubmit={form.handleSubmit((v) => request.mutate(v))} noValidate className="grid gap-3">
          <Field id={phoneId} label="Number retailers write to" error={error} hint="10-digit Indian number; +91 is added automatically.">
            <Input {...fieldA11y(phoneId, error)} type="tel" inputMode="tel" {...form.register("phone")} />
          </Field>
          <Button type="submit" variant="outline" className="justify-self-start" disabled={request.isPending}>
            {request.isPending ? "Sending…" : c.status === "REQUESTED" ? "Update request" : "Request connection"}
          </Button>
        </form>
      )}
      <UnknownSenders />
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Disconnect WhatsApp?"
        description="Retailers’ messages will no longer be read or answered. An administrator has to link the number again."
        confirmLabel="Disconnect"
        destructive
        pending={disconnect.isPending}
        onConfirm={() => disconnect.mutate()}
      />
    </div>
  )
}

/** Numbers whose messages were not processed because they belong to no retailer. */
function UnknownSenders() {
  const can = useCan()
  const qc = useQueryClient()
  const senders = useQuery({ queryKey: qk.unknownSenders, queryFn: whatsappApi.unknownSenders })
  const [adding, setAdding] = useState<string | null>(null)
  if (!senders.data?.length) return null
  return (
    <div className="rounded-md border border-[#f0dfba] bg-[#fbf3e4] p-3">
      <p className="font-medium text-[#8f6516]">Messages from unknown numbers</p>
      <p className="mt-0.5 text-xs text-[#8f6516]">
        No order was created for these. Add the number as a retailer, then ask them to send the message again.
      </p>
      <ul className="mt-2 divide-y divide-[#f0dfba]">
        {senders.data.map((s) => (
          <li key={s.phone} className="flex items-center justify-between gap-3 py-2">
            <span>
              <span className="font-medium">{s.phone}</span>
              <span className="block text-xs text-muted-foreground">
                {s.message_count} {s.message_count === 1 ? "message" : "messages"}, last {relativeTime(s.last_message_at)}
              </span>
            </span>
            {can(PERM.retailersWrite) ? (
              <Button size="sm" variant="outline" onClick={() => setAdding(s.phone)}>
                Add retailer
              </Button>
            ) : null}
          </li>
        ))}
      </ul>
      <RetailerFormDialog
        open={!!adding}
        onOpenChange={(o) => !o && setAdding(null)}
        initialPhone={adding ?? undefined}
        onSaved={() => qc.invalidateQueries({ queryKey: qk.unknownSenders })}
      />
    </div>
  )
}
