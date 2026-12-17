"use client"

import { useQuery } from "@tanstack/react-query"
import { useMemo } from "react"

import { qk } from "@/lib/api/keys"
import { categoriesApi, productsApi } from "@/lib/api/products"
import { retailersApi } from "@/lib/api/retailers"

/**
 * Orders, approvals and conversations reference retailers and products by id
 * only, so names are joined from these cached lists.
 */
export function useRetailers() {
  const q = useQuery({ queryKey: qk.retailers, queryFn: ({ signal }) => retailersApi.all(true, signal) })
  const byId = useMemo(() => new Map((q.data?.rows ?? []).map((r) => [r.id, r])), [q.data])
  return { ...q, rows: q.data?.rows, truncated: q.data?.truncated ?? false, byId }
}

export function useProducts() {
  const q = useQuery({ queryKey: qk.products, queryFn: ({ signal }) => productsApi.all(true, signal) })
  const byId = useMemo(() => new Map((q.data?.rows ?? []).map((p) => [p.id, p])), [q.data])
  return { ...q, rows: q.data?.rows, truncated: q.data?.truncated ?? false, byId }
}

export function useCategories() {
  const q = useQuery({ queryKey: qk.categories, queryFn: ({ signal }) => categoriesApi.all(true, signal) })
  const byId = useMemo(() => new Map((q.data?.rows ?? []).map((c) => [c.id, c])), [q.data])
  return { ...q, rows: q.data?.rows, byId }
}
