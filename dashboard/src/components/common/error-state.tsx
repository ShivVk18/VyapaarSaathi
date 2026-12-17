"use client"

import { AlertTriangleIcon, LockIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { ApiError, errorMessage } from "@/lib/api/client"
import { cn } from "@/lib/utils"

export function ErrorState({ error, onRetry, className }: { error: unknown; onRetry?: () => void; className?: string }) {
  const forbidden = error instanceof ApiError && error.status === 403
  const Icon = forbidden ? LockIcon : AlertTriangleIcon
  return (
    <div role="alert" className={cn("flex flex-col items-center justify-center px-6 py-10 text-center", className)}>
      <div className={cn("mb-3 rounded-full p-2.5", forbidden ? "bg-muted" : "bg-[#faeaea]")}>
        <Icon className={cn("size-5", forbidden ? "text-muted-foreground" : "text-destructive")} />
      </div>
      <p className="text-sm font-medium">{forbidden ? "Not available for your role" : "Couldn't load this"}</p>
      <p className="mt-1 max-w-sm text-sm text-muted-foreground">
        {forbidden ? "Ask the account owner if you need access." : errorMessage(error)}
      </p>
      {onRetry && !forbidden ? (
        <Button variant="outline" size="sm" className="mt-4" onClick={onRetry}>
          Try again
        </Button>
      ) : null}
    </div>
  )
}
