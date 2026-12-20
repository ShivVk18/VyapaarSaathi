import { cn } from "@/lib/utils"
import { humanize } from "@/lib/format"

type Tone = "neutral" | "info" | "warning" | "danger" | "success" | "primary"

const TONES: Record<string, Tone> = {
  // Orders
  RECEIVED: "info",
  NEEDS_CLARIFICATION: "warning",
  PENDING_APPROVAL: "warning",
  CONFIRMED: "primary",
  PROCESSING: "primary",
  DISPATCHED: "primary",
  DELIVERED: "success",
  REJECTED: "danger",
  CANCELLED: "neutral",
  // Approvals
  PENDING: "warning",
  APPROVED: "success",
  // Conversations
  ACTIVE: "success",
  CLOSED: "neutral",
  HANDOFF: "warning",
  NEEDS_HUMAN: "danger",
  // Stock
  IN_STOCK: "success",
  LOW_STOCK: "warning",
  OUT_OF_STOCK: "danger",
  NOT_TRACKED: "neutral",
  INACTIVE: "neutral",
  // Ledger
  CREDIT: "warning",
  PAYMENT: "success",
  ADJUSTMENT: "info",
  STOCK_IN: "success",
  STOCK_OUT: "info",
  RESERVED: "warning",
  RELEASED: "neutral",
  // WhatsApp connection
  WHATSAPP_NOT_CONNECTED: "neutral",
  WHATSAPP_REQUESTED: "warning",
  WHATSAPP_CONNECTED: "success",
  WHATSAPP_DISABLED: "neutral",
  // Insights
  critical: "danger",
  warning: "warning",
  info: "info",
}

const CLASSES: Record<Tone, string> = {
  neutral: "bg-muted text-muted-foreground border-border",
  info: "bg-[#eef3f6] text-[#3f6b80] border-[#d9e5ec]",
  warning: "bg-[#fbf3e4] text-[#8f6516] border-[#f0dfba]",
  danger: "bg-[#faeaea] text-[#a83c3c] border-[#f1d0d0]",
  success: "bg-[#e8f3ed] text-[#1f6e4a] border-[#cfe5d8]",
  primary: "bg-accent text-[#9a4d27] border-[#f0d9cc]",
}

export function StatusBadge({ status, label, className }: { status: string; label?: string; className?: string }) {
  const tone = TONES[status] ?? "neutral"
  return (
    <span
      className={cn(
        "inline-flex h-5 items-center rounded-md border px-1.5 text-[11px] font-medium whitespace-nowrap",
        CLASSES[tone],
        className,
      )}
    >
      {label ?? humanize(status)}
    </span>
  )
}
