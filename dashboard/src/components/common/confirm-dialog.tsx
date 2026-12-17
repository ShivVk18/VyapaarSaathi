"use client"

import { useState } from "react"

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"

/**
 * Confirmation before an action that can't be undone. With `reason`, asks for
 * a note that is passed to onConfirm (required when reason.required).
 */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel = "Confirm",
  destructive,
  pending,
  reason,
  onConfirm,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: string
  description?: React.ReactNode
  confirmLabel?: string
  destructive?: boolean
  pending?: boolean
  reason?: { label: string; required?: boolean; placeholder?: string; maxLength?: number }
  onConfirm: (reason: string) => void
}) {
  const [text, setText] = useState("")
  const invalid = !!reason?.required && text.trim().length === 0

  return (
    <AlertDialog
      open={open}
      onOpenChange={(o) => {
        if (!o) setText("")
        onOpenChange(o)
      }}
    >
      <AlertDialogContent className="sm:max-w-md">
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          {description ? <AlertDialogDescription asChild><div>{description}</div></AlertDialogDescription> : null}
        </AlertDialogHeader>
        {reason ? (
          <div className="grid gap-1.5">
            <Label htmlFor="confirm-reason">
              {reason.label}
              {reason.required ? null : <span className="font-normal text-muted-foreground"> (optional)</span>}
            </Label>
            <Textarea
              id="confirm-reason"
              value={text}
              maxLength={reason.maxLength ?? 500}
              placeholder={reason.placeholder}
              onChange={(e) => setText(e.target.value)}
              rows={3}
            />
          </div>
        ) : null}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={pending}>Cancel</AlertDialogCancel>
          <Button
            variant={destructive ? "destructive" : "default"}
            disabled={pending || invalid}
            onClick={() => onConfirm(text.trim())}
          >
            {pending ? "Working…" : confirmLabel}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
