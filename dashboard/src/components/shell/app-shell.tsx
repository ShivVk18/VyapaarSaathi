"use client"

import { useQueryClient } from "@tanstack/react-query"
import { useRouter } from "next/navigation"
import { useEffect, useState, useSyncExternalStore } from "react"

import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet"
import { logout } from "@/lib/api/auth"
import { cn } from "@/lib/utils"

import { Sidebar } from "./sidebar"
import { Topbar } from "./topbar"

const COLLAPSE_KEY = "vs.sidebar.collapsed"
const listeners = new Set<() => void>()
const subscribe = (cb: () => void) => {
  listeners.add(cb)
  return () => listeners.delete(cb)
}
// A UI preference only; nothing sensitive is kept in localStorage.
const readCollapsed = () => typeof window !== "undefined" && window.localStorage.getItem(COLLAPSE_KEY) === "1"
const setCollapsedPref = (value: boolean) => {
  window.localStorage.setItem(COLLAPSE_KEY, value ? "1" : "0")
  listeners.forEach((l) => l())
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const collapsed = useSyncExternalStore(subscribe, readCollapsed, () => false)
  const [mobileOpen, setMobileOpen] = useState(false)
  const [loggingOut, setLoggingOut] = useState(false)
  const qc = useQueryClient()
  const router = useRouter()

  const handleLogout = async () => {
    if (loggingOut) return
    setLoggingOut(true)
    try {
      await logout()
    } finally {
      qc.clear()
      router.replace("/login")
    }
  }

  useEffect(() => {
    const mq = window.matchMedia("(min-width: 1024px)")
    const onChange = () => mq.matches && setMobileOpen(false)
    mq.addEventListener("change", onChange)
    return () => mq.removeEventListener("change", onChange)
  }, [])

  return (
    <div className="flex min-h-svh">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded focus:bg-card focus:px-3 focus:py-2">
        Skip to content
      </a>
      <aside
        className={cn(
          "sticky top-0 hidden h-svh shrink-0 border-r transition-[width] duration-150 lg:block",
          collapsed ? "w-16" : "w-60",
        )}
      >
        <Sidebar collapsed={collapsed} onToggleCollapsed={() => setCollapsedPref(!collapsed)} onLogout={handleLogout} />
      </aside>

      <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
        <SheetContent side="left" className="w-64 p-0" showCloseButton={false}>
          <SheetTitle className="sr-only">Navigation</SheetTitle>
          <Sidebar collapsed={false} mobile onNavigate={() => setMobileOpen(false)} onLogout={handleLogout} />
        </SheetContent>
      </Sheet>

      <div className="flex min-w-0 flex-1 flex-col">
        <Topbar onOpenMobileNav={() => setMobileOpen(true)} onLogout={handleLogout} />
        <main id="main" className="mx-auto w-full max-w-[1400px] flex-1 px-4 py-6 lg:px-6">
          {children}
        </main>
      </div>
    </div>
  )
}
