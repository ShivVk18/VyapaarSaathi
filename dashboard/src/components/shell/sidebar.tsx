"use client"

import { LogOutIcon, PanelLeftCloseIcon, PanelLeftOpenIcon } from "lucide-react"
import Link from "next/link"
import { usePathname } from "next/navigation"

import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { cn } from "@/lib/utils"

import { activeItem, NAV } from "./nav"
import { useDistributor, useMe } from "./session"

export function Sidebar({
  collapsed,
  onToggleCollapsed,
  onNavigate,
  onLogout,
  mobile,
}: {
  collapsed: boolean
  onToggleCollapsed?: () => void
  onNavigate?: () => void
  onLogout: () => void
  mobile?: boolean
}) {
  const pathname = usePathname()
  const active = activeItem(pathname)
  const { data: distributor, isLoading } = useDistributor()
  const { data: me } = useMe()

  return (
    <div className="flex h-full flex-col bg-sidebar">
      <div className={cn("flex h-14 items-center border-b px-3", collapsed ? "justify-center" : "justify-between")}>
        <Link href="/dashboard" onClick={onNavigate} className="flex items-center gap-2 rounded-md px-1">
          {collapsed ? (
            <span className="font-heading text-lg font-medium" aria-hidden="true">
              V
            </span>
          ) : null}
          {collapsed ? (
            <span className="sr-only">VyapaarSaathi</span>
          ) : (
            <span className="font-heading text-lg font-medium tracking-[-0.015em]">VyapaarSaathi</span>
          )}
        </Link>
        {!mobile && !collapsed && onToggleCollapsed ? (
          <Button variant="ghost" size="icon-sm" onClick={onToggleCollapsed} aria-label="Collapse sidebar">
            <PanelLeftCloseIcon />
          </Button>
        ) : null}
      </div>

      <nav aria-label="Main" className="flex-1 overflow-y-auto p-2">
        <ul className="grid gap-0.5">
          {NAV.map((item) => {
            const isActive = active?.href === item.href
            const link = (
              <Link
                href={item.href}
                onClick={onNavigate}
                aria-current={isActive ? "page" : undefined}
                className={cn(
                  "flex h-9 items-center gap-2.5 rounded-md px-2.5 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground",
                  isActive && "bg-accent font-medium text-foreground hover:bg-accent",
                  collapsed && "justify-center px-0",
                )}
              >
                <item.icon className={cn("size-4 shrink-0", isActive && "text-primary")} />
                {collapsed ? <span className="sr-only">{item.label}</span> : <span className="truncate">{item.label}</span>}
              </Link>
            )
            return (
              <li key={item.href}>
                {collapsed ? (
                  <Tooltip>
                    <TooltipTrigger asChild>{link}</TooltipTrigger>
                    <TooltipContent side="right">{item.label}</TooltipContent>
                  </Tooltip>
                ) : (
                  link
                )}
              </li>
            )
          })}
        </ul>
      </nav>

      <div className="border-t p-2">
        {!mobile && collapsed && onToggleCollapsed ? (
          <Button variant="ghost" size="icon" className="mb-1 w-full" onClick={onToggleCollapsed} aria-label="Expand sidebar">
            <PanelLeftOpenIcon />
          </Button>
        ) : null}
        {!collapsed ? (
          <div className="mb-1 rounded-md px-2.5 py-2">
            {isLoading ? (
              <Skeleton className="h-8 w-full" />
            ) : (
              <>
                <p className="truncate text-sm font-medium" title={distributor?.business_name}>
                  {distributor?.business_name ?? "—"}
                </p>
                <p className="truncate text-xs text-muted-foreground">
                  {me ? `${me.name} · ${me.role === "OWNER" ? "Owner" : "Staff"}` : ""}
                </p>
              </>
            )}
          </div>
        ) : null}
        <Button
          variant="ghost"
          className={cn("w-full justify-start text-muted-foreground", collapsed && "justify-center")}
          onClick={onLogout}
          aria-label="Log out"
        >
          <LogOutIcon />
          {collapsed ? null : "Log out"}
        </Button>
      </div>
    </div>
  )
}
