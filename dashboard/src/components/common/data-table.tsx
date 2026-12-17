"use client"

import { ChevronLeftIcon, ChevronRightIcon } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { cn } from "@/lib/utils"

import { EmptyState } from "./empty-state"
import { ErrorState } from "./error-state"
import { TableSkeleton } from "./loading-skeleton"

export type Column<T> = {
  key: string
  header: React.ReactNode
  cell: (row: T) => React.ReactNode
  align?: "left" | "right" | "center"
  className?: string
  /** Hide on narrow screens. */
  hideBelow?: "sm" | "md" | "lg"
}

const HIDE: Record<string, string> = { sm: "hidden sm:table-cell", md: "hidden md:table-cell", lg: "hidden lg:table-cell" }

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  loading,
  error,
  onRetry,
  onRowClick,
  selectedKey,
  empty,
  caption,
}: {
  columns: Column<T>[]
  rows: T[] | undefined
  rowKey: (row: T) => string
  loading?: boolean
  error?: unknown
  onRetry?: () => void
  onRowClick?: (row: T) => void
  selectedKey?: string | null
  empty?: React.ReactNode
  caption: string
}) {
  if (loading) return <TableSkeleton columns={Math.min(columns.length, 6)} />
  if (error) return <ErrorState error={error} onRetry={onRetry} />
  if (!rows || rows.length === 0) return <>{empty ?? <EmptyState title="Nothing here yet" />}</>

  return (
    <Table aria-label={caption}>
      <TableHeader>
        <TableRow className="hover:bg-transparent">
          {columns.map((c) => (
            <TableHead
              key={c.key}
              className={cn(
                "h-9 bg-muted/50 text-xs font-medium text-muted-foreground",
                c.align === "right" && "text-right",
                c.align === "center" && "text-center",
                c.hideBelow && HIDE[c.hideBelow],
                c.className,
              )}
            >
              {c.header}
            </TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((row) => {
          const key = rowKey(row)
          return (
            <TableRow
              key={key}
              data-state={selectedKey === key ? "selected" : undefined}
              className={cn(onRowClick && "cursor-pointer", "data-[state=selected]:bg-accent")}
              onClick={onRowClick ? () => onRowClick(row) : undefined}
              onKeyDown={
                onRowClick
                  ? (e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault()
                        onRowClick(row)
                      }
                    }
                  : undefined
              }
              tabIndex={onRowClick ? 0 : undefined}
            >
              {columns.map((c) => (
                <TableCell
                  key={c.key}
                  className={cn(
                    "py-2.5 text-sm",
                    c.align === "right" && "tabular text-right",
                    c.align === "center" && "text-center",
                    c.hideBelow && HIDE[c.hideBelow],
                    c.className,
                  )}
                >
                  {c.cell(row)}
                </TableCell>
              ))}
            </TableRow>
          )
        })}
      </TableBody>
    </Table>
  )
}

export function Pager({
  page,
  hasMore,
  onPage,
  count,
  pageSize,
  disabled,
}: {
  page: number
  hasMore: boolean
  onPage: (page: number) => void
  count: number
  pageSize: number
  disabled?: boolean
}) {
  if (page === 0 && !hasMore) {
    return count > 0 ? <div className="border-t px-4 py-2.5 text-xs text-muted-foreground">{count} shown</div> : null
  }
  const from = page * pageSize + 1
  const to = page * pageSize + count
  return (
    <nav aria-label="Pagination" className="flex items-center justify-between border-t px-4 py-2">
      <span className="text-xs text-muted-foreground">
        {count > 0 ? `${from}–${to}` : "No rows"} · page {page + 1}
      </span>
      <div className="flex gap-1">
        <Button variant="outline" size="sm" onClick={() => onPage(page - 1)} disabled={disabled || page === 0}>
          <ChevronLeftIcon /> Previous
        </Button>
        <Button variant="outline" size="sm" onClick={() => onPage(page + 1)} disabled={disabled || !hasMore}>
          Next <ChevronRightIcon />
        </Button>
      </div>
    </nav>
  )
}

/** Client-side pagination for lists the API returns whole. */
export function paginate<T>(rows: T[], page: number, pageSize: number) {
  const start = page * pageSize
  return { rows: rows.slice(start, start + pageSize), hasMore: rows.length > start + pageSize }
}
