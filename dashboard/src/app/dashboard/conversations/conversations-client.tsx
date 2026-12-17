"use client"

import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query"
import { ArrowLeftIcon, BotIcon, MessageSquareIcon, UserRoundIcon } from "lucide-react"
import Link from "next/link"
import { usePathname, useRouter, useSearchParams } from "next/navigation"
import { useEffect, useMemo, useRef, useState } from "react"
import { toast } from "sonner"

import { ConfirmDialog } from "@/components/common/confirm-dialog"
import { Pager } from "@/components/common/data-table"
import { EmptyState } from "@/components/common/empty-state"
import { ErrorState } from "@/components/common/error-state"
import { FilterSelect } from "@/components/common/filter-bar"
import { TableSkeleton } from "@/components/common/loading-skeleton"
import { PageHeader } from "@/components/common/page-header"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useCan, useMe } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { useRetailers } from "@/hooks/use-lookups"
import { api } from "@/lib/api/client"
import { conversationsApi } from "@/lib/api/conversations"
import { qk } from "@/lib/api/keys"
import type { ConversationStatus, Message, OrderDraft } from "@/lib/api/types"
import { formatDateTime, formatINR, formatQty, formatTime, humanize, relativeTime } from "@/lib/format"
import { cn } from "@/lib/utils"

const PAGE_SIZE = 25

export function ConversationsClient() {
  const router = useRouter()
  const pathname = usePathname()
  const params = useSearchParams()
  const retailers = useRetailers()
  const [status, setStatus] = useState("")
  const [page, setPage] = useState(0)
  const selectedId = params.get("id")

  const select = (id: string | null) => router.replace(id ? `${pathname}?id=${id}` : pathname, { scroll: false })

  const list = useQuery({
    queryKey: [...qk.conversations, "list", status, page],
    queryFn: ({ signal }) => conversationsApi.list(page, PAGE_SIZE, (status || undefined) as ConversationStatus | undefined, signal),
    placeholderData: keepPreviousData,
    refetchInterval: 30_000,
  })
  // Latest message per conversation on this page (the list endpoint has no preview).
  const previews = useQueries({
    queries: (list.data?.rows ?? []).map((c) => ({
      queryKey: [...qk.conversations, "preview", c.id, c.last_message_at],
      queryFn: () => api.get<Message[]>(`/conversations/${c.id}/messages`, { limit: 1, order: "desc" }),
      enabled: !!c.last_message_at,
      staleTime: 60_000,
    })),
  })
  const previewById = useMemo(() => {
    const m = new Map<string, Message>()
    previews.forEach((q) => q.data?.[0] && m.set(q.data[0].conversation_id, q.data[0]))
    return m
  }, [previews])

  const rows = list.data?.rows ?? []
  const noConversationsAtAll = !list.isLoading && !list.error && rows.length === 0 && !status && page === 0

  return (
    <div className="space-y-4">
      <PageHeader title="Conversations" description="WhatsApp chats with retailers, and the orders the assistant extracted from them." />
      {noConversationsAtAll ? (
        <div className="rounded-lg border bg-card">
          <EmptyState icon={MessageSquareIcon} title="No conversations yet" description="WhatsApp conversations will appear here once your integration is connected." />
        </div>
      ) : (
        <div className="grid min-h-[calc(100svh-12rem)] overflow-hidden rounded-lg border bg-card lg:grid-cols-[22rem_1fr]">
          <aside className={cn("flex min-h-0 flex-col border-r", selectedId && "hidden lg:flex")}>
            <div className="border-b p-3">
              <FilterSelect
                label="Status"
                value={status}
                onChange={(v) => {
                  setStatus(v)
                  setPage(0)
                }}
                allLabel="All conversations"
                className="w-full"
                options={[
                  { value: "NEEDS_HUMAN", label: "Needs a person" },
                  { value: "HANDOFF", label: "Handed to staff" },
                  { value: "ACTIVE", label: "AI handling" },
                  { value: "CLOSED", label: "Closed" },
                ]}
              />
            </div>
            {list.isLoading ? (
              <TableSkeleton rows={8} columns={2} />
            ) : list.error ? (
              <ErrorState error={list.error} onRetry={() => list.refetch()} />
            ) : rows.length === 0 ? (
              <EmptyState title="No conversations match" />
            ) : (
              <ul className="flex-1 divide-y overflow-y-auto" aria-label="Conversations">
                {rows.map((c) => {
                  const r = retailers.byId.get(c.retailer_id)
                  const last = previewById.get(c.id)
                  return (
                    <li key={c.id}>
                      <button
                        type="button"
                        onClick={() => select(c.id)}
                        aria-current={selectedId === c.id ? "true" : undefined}
                        className={cn("w-full px-3 py-2.5 text-left hover:bg-muted/60", selectedId === c.id && "bg-accent hover:bg-accent")}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate text-sm font-medium">{r?.name ?? "Unknown retailer"}</span>
                          <span className="shrink-0 text-[11px] text-muted-foreground">{relativeTime(c.last_message_at ?? c.created_at)}</span>
                        </div>
                        <div className="mt-0.5 flex items-center justify-between gap-2">
                          <span className="truncate text-xs text-muted-foreground">
                            {last ? `${last.direction === "OUTBOUND" ? "You: " : ""}${last.content ?? `[${humanize(last.message_type)}]`}` : (r?.phone ?? "")}
                          </span>
                          <StatusBadge status={c.status} label={STATUS_LABEL[c.status]} />
                        </div>
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
            {!list.isLoading && !list.error ? <Pager page={page} pageSize={PAGE_SIZE} hasMore={list.data?.hasMore ?? false} count={rows.length} onPage={setPage} disabled={list.isFetching} /> : null}
          </aside>
          <section className={cn("min-h-0 min-w-0", !selectedId && "hidden lg:block")}>
            {selectedId ? (
              <ConversationDetail id={selectedId} onBack={() => select(null)} />
            ) : (
              <EmptyState className="h-full" icon={MessageSquareIcon} title="Select a conversation" description="Messages, the extracted order and any open questions appear here." />
            )}
          </section>
        </div>
      )}
    </div>
  )
}

const STATUS_LABEL: Record<ConversationStatus, string> = {
  ACTIVE: "AI handling",
  HANDOFF: "Staff",
  NEEDS_HUMAN: "Needs person",
  CLOSED: "Closed",
}

function ConversationDetail({ id, onBack }: { id: string; onBack: () => void }) {
  const can = useCan()
  const { data: me } = useMe()
  const qc = useQueryClient()
  const retailers = useRetailers()
  const [action, setAction] = useState<"handoff" | "resume" | "close" | null>(null)
  const endRef = useRef<HTMLDivElement>(null)

  const conv = useQuery({ queryKey: qk.conversation(id), queryFn: () => conversationsApi.get(id), refetchInterval: 20_000 })
  const messages = useQuery({ queryKey: [...qk.conversation(id), "messages"], queryFn: () => conversationsApi.messages(id), refetchInterval: 20_000 })
  const drafts = useQuery({ queryKey: [...qk.conversation(id), "drafts"], queryFn: () => conversationsApi.drafts(id), refetchInterval: 20_000 })

  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" })
  }, [messages.data?.length, id])

  const act = useMutation({
    mutationFn: ({ kind, reason }: { kind: "handoff" | "resume" | "close"; reason: string }) =>
      kind === "handoff" ? conversationsApi.handoff(id, reason) : kind === "resume" ? conversationsApi.resumeAi(id) : conversationsApi.close(id),
    onSuccess: (_d, { kind }) => {
      toast.success(kind === "handoff" ? "You’re now handling this conversation." : kind === "resume" ? "The assistant is handling this conversation again." : "Conversation closed.")
      setAction(null)
      qc.invalidateQueries({ queryKey: qk.conversations })
    },
    onError: () => setAction(null),
  })

  const c = conv.data
  const r = c ? retailers.byId.get(c.retailer_id) : undefined
  const canAct = can(PERM.conversationsParticipate)
  const draft = drafts.data?.[0]

  if (conv.isLoading) return <TableSkeleton rows={8} columns={2} />
  if (conv.error) return <ErrorState error={conv.error} onRetry={() => conv.refetch()} />
  if (!c) return null

  return (
    <div className="flex h-full min-h-0 flex-col xl:flex-row">
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <header className="flex flex-wrap items-center gap-2 border-b px-3 py-2.5">
          <Button variant="ghost" size="icon-sm" className="lg:hidden" onClick={onBack} aria-label="Back to conversations">
            <ArrowLeftIcon />
          </Button>
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm font-semibold">
              {r ? (
                <Link href={`/dashboard/retailers?id=${r.id}`} className="hover:underline">
                  {r.name}
                </Link>
              ) : (
                "Unknown retailer"
              )}
            </p>
            <p className="text-xs text-muted-foreground">{r?.phone} · WhatsApp</p>
          </div>
          <StatusBadge status={c.status} label={STATUS_LABEL[c.status]} />
          {canAct && c.status !== "CLOSED" ? (
            <div className="flex gap-1">
              {c.status === "ACTIVE" || c.status === "NEEDS_HUMAN" ? (
                <Button size="sm" variant="outline" onClick={() => setAction("handoff")}>
                  Take over
                </Button>
              ) : null}
              {(c.status === "HANDOFF" || c.status === "NEEDS_HUMAN") && (c.assigned_user_id === me?.id || me?.role === "OWNER") ? (
                <Button size="sm" variant="outline" onClick={() => setAction("resume")}>
                  Resume AI
                </Button>
              ) : null}
              <Button size="sm" variant="ghost" onClick={() => setAction("close")}>
                Close
              </Button>
            </div>
          ) : null}
        </header>

        {c.status === "NEEDS_HUMAN" || c.status === "HANDOFF" ? (
          <div className={cn("flex items-center gap-2 border-b px-3 py-2 text-sm", c.status === "NEEDS_HUMAN" ? "bg-[#faeaea] text-[#a83c3c]" : "bg-[#fbf3e4] text-[#8f6516]")}>
            <UserRoundIcon className="size-4" />
            {c.status === "NEEDS_HUMAN"
              ? "The assistant asked for a person to step in."
              : c.assigned_user_id === me?.id
                ? "You are handling this conversation; the assistant won’t reply."
                : "A staff member is handling this conversation; the assistant won’t reply."}
          </div>
        ) : null}

        <div className="min-h-64 flex-1 space-y-2 overflow-y-auto bg-background/60 p-3" aria-live="polite">
          {messages.isLoading ? (
            <TableSkeleton rows={6} columns={1} />
          ) : messages.error ? (
            <ErrorState error={messages.error} onRetry={() => messages.refetch()} />
          ) : !messages.data?.length ? (
            <EmptyState title="No messages in this conversation" />
          ) : (
            messages.data.map((m) => <Bubble key={m.id} m={m} />)
          )}
          <div ref={endRef} />
        </div>
        <p className="border-t px-3 py-2 text-xs text-muted-foreground">Replies are sent over WhatsApp by the assistant or your WhatsApp integration; this view is read-only.</p>
      </div>

      <aside className="border-t xl:w-80 xl:border-t-0 xl:border-l">
        <DraftPanel draft={draft} loading={drafts.isLoading} error={drafts.error} onRetry={() => drafts.refetch()} />
      </aside>

      <ConfirmDialog
        open={action !== null}
        onOpenChange={(o) => !o && setAction(null)}
        title={action === "handoff" ? "Take over this conversation?" : action === "resume" ? "Hand back to the assistant?" : "Close this conversation?"}
        description={
          action === "handoff"
            ? "The assistant stops replying until you resume it."
            : action === "resume"
              ? "The assistant will reply to new messages again."
              : "History is kept. The retailer’s next message starts a new conversation."
        }
        confirmLabel={action === "handoff" ? "Take over" : action === "resume" ? "Resume AI" : "Close"}
        reason={action === "handoff" ? { label: "Reason", required: true, placeholder: "e.g. Retailer wants to negotiate price" } : undefined}
        pending={act.isPending}
        onConfirm={(reason) => action && act.mutate({ kind: action, reason })}
      />
    </div>
  )
}

function Bubble({ m }: { m: Message }) {
  const out = m.direction === "OUTBOUND"
  const who = m.sender_type === "AI_AGENT" ? "Assistant" : m.sender_type === "STAFF" ? "Staff" : m.sender_type === "SYSTEM" ? "System" : null
  return (
    <div className={cn("flex", out ? "justify-end" : "justify-start")}>
      <div className={cn("max-w-[80%] rounded-lg border px-3 py-2 text-sm shadow-xs", out ? "border-[#f0d9cc] bg-accent" : "bg-card")}>
        {out && who ? (
          <p className="mb-0.5 flex items-center gap-1 text-[11px] font-medium text-muted-foreground">
            {m.sender_type === "AI_AGENT" ? <BotIcon className="size-3" /> : null}
            {who}
          </p>
        ) : null}
        {m.content ? (
          <p className="break-words whitespace-pre-wrap">{m.content}</p>
        ) : (
          <p className="text-muted-foreground italic">[{humanize(m.message_type)} message]</p>
        )}
        <p className="mt-1 flex items-center justify-end gap-1.5 text-[10px] text-muted-foreground">
          {m.processing_status === "FAILED" ? <span className="font-medium text-destructive">Processing failed</span> : null}
          <time dateTime={m.created_at} title={formatDateTime(m.created_at)}>
            {formatTime(m.created_at)}
          </time>
        </p>
      </div>
    </div>
  )
}

function DraftPanel({ draft, loading, error, onRetry }: { draft?: OrderDraft; loading: boolean; error: unknown; onRetry: () => void }) {
  return (
    <div className="p-3">
      <h3 className="mb-2 text-sm font-semibold">Extracted order</h3>
      {loading ? (
        <TableSkeleton rows={4} columns={2} />
      ) : error ? (
        <ErrorState error={error} onRetry={onRetry} />
      ) : !draft ? (
        <p className="rounded-md border border-dashed p-3 text-sm text-muted-foreground">No order has been extracted from this conversation.</p>
      ) : (
        <div className="space-y-3 text-sm">
          <div className="flex flex-wrap items-center gap-1.5">
            <StatusBadge status={draft.status === "ACTIVE" ? "RECEIVED" : draft.status} label={draft.status === "ACTIVE" ? "Draft" : humanize(draft.status)} />
            {draft.decision ? <StatusBadge status={draft.decision === "READY_FOR_CONFIRMATION" ? "CONFIRMED" : "NEEDS_CLARIFICATION"} label={humanize(draft.decision)} /> : null}
            <span className="text-xs text-muted-foreground">v{draft.version}</span>
          </div>
          <ul className="divide-y rounded-md border">
            {draft.lines.length === 0 ? <li className="px-3 py-2 text-muted-foreground">No items yet.</li> : null}
            {draft.lines.map((l) => (
              <li key={l.line_id} className="px-3 py-2">
                <div className="flex justify-between gap-2">
                  <span className={cn("min-w-0", !l.product_id && "text-warning")}>{l.product_name ?? `“${l.product_mention ?? "?"}” (not matched)`}</span>
                  <span className="tabular shrink-0">
                    {l.quantity ? formatQty(l.quantity) : "?"} {l.product_unit ?? l.unit_mention ?? ""}
                  </span>
                </div>
                {l.subtotal ? <p className="tabular text-right text-xs text-muted-foreground">{formatINR(l.subtotal)}</p> : null}
                {l.unresolved_reason ? <p className="text-xs text-muted-foreground">{humanize(l.unresolved_reason)}</p> : null}
              </li>
            ))}
          </ul>
          {draft.total_amount ? (
            <p className="flex justify-between font-medium">
              <span>Total</span>
              <span className="tabular">{formatINR(draft.total_amount)}</span>
            </p>
          ) : null}
          {draft.clarifications.length > 0 ? (
            <div>
              <p className="mb-1 text-xs font-medium text-muted-foreground uppercase">Questions for the retailer</p>
              <ul className="space-y-1">
                {draft.clarifications.map((q, i) => (
                  <li key={String(q.id ?? i)} className="rounded-md border border-[#f0dfba] bg-[#fbf3e4] px-2.5 py-1.5 text-xs text-[#6f5014]">
                    {String(q.question ?? q.message ?? humanize(String(q.type ?? "clarification")))}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {draft.warnings.length > 0 ? (
            <div>
              <p className="mb-1 text-xs font-medium text-muted-foreground uppercase">Warnings</p>
              <ul className="space-y-1">
                {draft.warnings.map((w, i) => (
                  <li key={i} className="rounded-md border px-2.5 py-1.5 text-xs">
                    {String(w.message ?? humanize(String(w.code ?? "warning")))}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {draft.order_id ? (
            <Button variant="outline" size="sm" asChild className="w-full">
              <Link href={`/dashboard/orders?id=${draft.order_id}`}>Open placed order</Link>
            </Button>
          ) : null}
          <p className="text-[11px] text-muted-foreground">Updated {formatDateTime(draft.updated_at)}</p>
        </div>
      )}
    </div>
  )
}

