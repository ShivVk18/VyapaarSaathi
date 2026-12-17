"use client"

import { useQuery } from "@tanstack/react-query"
import { PackageIcon, SearchIcon, StoreIcon } from "lucide-react"
import { useRouter } from "next/navigation"
import { useId, useMemo, useRef, useState } from "react"

import { Input } from "@/components/ui/input"
import { qk } from "@/lib/api/keys"
import { productsApi } from "@/lib/api/products"
import { retailersApi } from "@/lib/api/retailers"
import { cn } from "@/lib/utils"

type Result = { id: string; kind: "retailer" | "product"; title: string; subtitle: string; href: string }

/**
 * Finds retailers (name/phone) and products (name/SKU). The API has no text
 * search, so this filters the cached lists the Retailers and Products pages
 * also use.
 */
export function GlobalSearch() {
  const router = useRouter()
  const listId = useId()
  const [q, setQ] = useState("")
  const [open, setOpen] = useState(false)
  const [cursor, setCursor] = useState(0)
  const blurTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const enabled = open && q.trim().length >= 2

  const retailers = useQuery({ queryKey: qk.retailers, queryFn: ({ signal }) => retailersApi.all(true, signal), enabled })
  const products = useQuery({ queryKey: qk.products, queryFn: ({ signal }) => productsApi.all(true, signal), enabled })

  const results = useMemo<Result[]>(() => {
    const needle = q.trim().toLowerCase()
    if (needle.length < 2) return []
    const digits = needle.replace(/\D/g, "")
    const r: Result[] = (retailers.data?.rows ?? [])
      .filter((x) => x.name.toLowerCase().includes(needle) || (digits.length >= 3 && x.phone.includes(digits)))
      .slice(0, 5)
      .map((x) => ({ id: x.id, kind: "retailer", title: x.name, subtitle: x.phone, href: `/dashboard/retailers?id=${x.id}` }))
    const p: Result[] = (products.data?.rows ?? [])
      .filter((x) => x.name.toLowerCase().includes(needle) || x.sku.toLowerCase().includes(needle))
      .slice(0, 5)
      .map((x) => ({ id: x.id, kind: "product", title: x.name, subtitle: x.sku, href: `/dashboard/products?id=${x.id}` }))
    return [...r, ...p]
  }, [q, retailers.data, products.data])

  const go = (r: Result) => {
    setOpen(false)
    setQ("")
    router.push(r.href)
  }

  const loading = enabled && (retailers.isLoading || products.isLoading)

  return (
    <div className="relative w-full max-w-sm">
      <SearchIcon className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
      <Input
        type="search"
        role="combobox"
        aria-expanded={open && q.trim().length >= 2}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-label="Search retailers and products"
        placeholder="Search retailers, products…"
        className="bg-background pl-8 [&::-webkit-search-cancel-button]:hidden"
        value={q}
        onChange={(e) => {
          setQ(e.target.value)
          setCursor(0)
          setOpen(true)
        }}
        onFocus={() => setOpen(true)}
        onBlur={() => {
          blurTimer.current = setTimeout(() => setOpen(false), 150)
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") {
            e.preventDefault()
            setCursor((c) => Math.min(c + 1, results.length - 1))
          } else if (e.key === "ArrowUp") {
            e.preventDefault()
            setCursor((c) => Math.max(c - 1, 0))
          } else if (e.key === "Enter" && results[cursor]) {
            e.preventDefault()
            go(results[cursor])
          } else if (e.key === "Escape") {
            setOpen(false)
          }
        }}
      />
      {open && q.trim().length >= 2 ? (
        <div
          id={listId}
          role="listbox"
          className="absolute top-full right-0 left-0 z-50 mt-1 overflow-hidden rounded-md border bg-popover shadow-md"
          onMouseDown={() => blurTimer.current && clearTimeout(blurTimer.current)}
        >
          {loading ? (
            <p className="px-3 py-3 text-sm text-muted-foreground">Searching…</p>
          ) : results.length === 0 ? (
            <p className="px-3 py-3 text-sm text-muted-foreground">No retailers or products match “{q.trim()}”.</p>
          ) : (
            results.map((r, i) => {
              const Icon = r.kind === "retailer" ? StoreIcon : PackageIcon
              return (
                <button
                  key={`${r.kind}-${r.id}`}
                  type="button"
                  role="option"
                  aria-selected={i === cursor}
                  onClick={() => go(r)}
                  onMouseEnter={() => setCursor(i)}
                  className={cn("flex w-full items-center gap-2.5 px-3 py-2 text-left text-sm", i === cursor && "bg-muted")}
                >
                  <Icon className="size-4 shrink-0 text-muted-foreground" />
                  <span className="min-w-0 flex-1 truncate">{r.title}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">{r.subtitle}</span>
                </button>
              )
            })
          )}
        </div>
      ) : null}
    </div>
  )
}
