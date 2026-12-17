"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { BellIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { ApiError } from "@/lib/api/client"
import { qk } from "@/lib/api/keys"
import { settingsApi } from "@/lib/api/settings"
import { relativeTime } from "@/lib/format"

/** Unread staff notifications (approval requests, stock exceptions, reminders). */
export function NotificationsMenu() {
  const qc = useQueryClient()
  const { data, isLoading, error } = useQuery({
    queryKey: qk.notifications,
    queryFn: () => settingsApi.unreadNotifications(20),
    refetchInterval: 60_000,
  })
  const markRead = useMutation({
    mutationFn: settingsApi.markRead,
    onSuccess: () => qc.invalidateQueries({ queryKey: qk.notifications }),
  })
  const count = data?.length ?? 0
  const forbidden = error instanceof ApiError && error.status === 403

  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon" aria-label={count ? `Notifications, ${count} unread` : "Notifications"} className="relative">
          <BellIcon />
          {count > 0 ? (
            <span className="absolute top-1 right-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-primary px-1 text-[10px] font-semibold text-primary-foreground">
              {count >= 20 ? "20+" : count}
            </span>
          ) : null}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 p-0">
        <div className="border-b px-3 py-2 text-sm font-semibold">Notifications</div>
        <div className="max-h-96 overflow-y-auto">
          {isLoading ? (
            <p className="px-3 py-6 text-center text-sm text-muted-foreground">Loading…</p>
          ) : forbidden ? (
            <p className="px-3 py-6 text-center text-sm text-muted-foreground">Notifications aren&apos;t available for your role.</p>
          ) : error ? (
            <p className="px-3 py-6 text-center text-sm text-muted-foreground">Couldn&apos;t load notifications.</p>
          ) : count === 0 ? (
            <p className="px-3 py-6 text-center text-sm text-muted-foreground">You&apos;re all caught up.</p>
          ) : (
            <ul className="divide-y">
              {data!.map((n) => (
                <li key={n.id} className="px-3 py-2.5">
                  <div className="flex items-start justify-between gap-2">
                    <p className="text-sm font-medium">{n.title}</p>
                    <span className="shrink-0 text-[11px] text-muted-foreground">{relativeTime(n.created_at)}</span>
                  </div>
                  {n.body ? <p className="mt-0.5 line-clamp-2 text-xs text-muted-foreground">{n.body}</p> : null}
                  <Button
                    variant="link"
                    size="xs"
                    className="mt-1 h-auto px-0"
                    disabled={markRead.isPending}
                    onClick={() => markRead.mutate(n.id)}
                  >
                    Mark as read
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </PopoverContent>
    </Popover>
  )
}
