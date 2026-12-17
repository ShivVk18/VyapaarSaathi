"use client"

import { MenuIcon } from "lucide-react"
import Link from "next/link"
import { usePathname } from "next/navigation"

import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"

import { GlobalSearch } from "./global-search"
import { activeItem } from "./nav"
import { NotificationsMenu } from "./notifications-menu"
import { useDistributor, useMe } from "./session"

function initials(name?: string) {
  if (!name) return "?"
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((p) => p[0]!.toUpperCase())
    .join("")
}

export function Topbar({ onOpenMobileNav, onLogout }: { onOpenMobileNav: () => void; onLogout: () => void }) {
  const pathname = usePathname()
  const item = activeItem(pathname)
  const { data: me } = useMe()
  const { data: distributor } = useDistributor()

  return (
    <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b bg-card/95 px-4 backdrop-blur supports-[backdrop-filter]:bg-card/80 lg:px-6">
      <Button variant="ghost" size="icon" className="lg:hidden" onClick={onOpenMobileNav} aria-label="Open navigation">
        <MenuIcon />
      </Button>

      <div className="min-w-0 flex-1 lg:flex-none lg:w-56">
        <nav aria-label="Breadcrumb" className="hidden text-xs text-muted-foreground sm:block">
          <ol className="flex items-center gap-1">
            <li>
              <Link href="/dashboard" className="hover:text-foreground">
                {distributor?.business_name ?? "Home"}
              </Link>
            </li>
            {item && item.href !== "/dashboard" ? (
              <>
                <li aria-hidden>/</li>
                <li aria-current="page" className="truncate">{item.label}</li>
              </>
            ) : null}
          </ol>
        </nav>
        <p className="truncate text-sm font-semibold">{item?.label ?? "Dashboard"}</p>
      </div>

      <div className="hidden flex-1 justify-center md:flex">
        <GlobalSearch />
      </div>

      <div className="ml-auto flex items-center gap-1">
        <NotificationsMenu />
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" className="h-9 gap-2 px-1.5" aria-label="Account menu">
              <Avatar className="size-7">
                <AvatarFallback className="bg-accent text-xs font-semibold text-primary">{initials(me?.name)}</AvatarFallback>
              </Avatar>
              <span className="hidden max-w-32 truncate text-sm sm:inline">{me?.name ?? ""}</span>
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-60">
            <DropdownMenuLabel className="font-normal">
              <p className="truncate text-sm font-medium">{me?.name}</p>
              <p className="truncate text-xs text-muted-foreground">{me?.email}</p>
              <p className="mt-1 truncate text-xs text-muted-foreground">
                {distributor?.business_name} · {me?.role === "OWNER" ? "Owner" : "Staff"}
              </p>
            </DropdownMenuLabel>
            <DropdownMenuSeparator />
            <DropdownMenuItem asChild>
              <Link href="/dashboard/settings">Settings</Link>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={onLogout}>Log out</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </header>
  )
}
