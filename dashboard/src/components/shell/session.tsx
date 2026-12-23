"use client"

import { useQuery } from "@tanstack/react-query"
import { useSyncExternalStore } from "react"

import { authApi } from "@/lib/api/auth"
import { qk } from "@/lib/api/keys"
import { onboardingApi } from "@/lib/api/onboarding"

export function useMe() {
  return useQuery({ queryKey: qk.me, queryFn: authApi.me, staleTime: 5 * 60_000 })
}

export function useDistributor() {
  return useQuery({ queryKey: qk.distributor, queryFn: authApi.distributor, staleTime: 5 * 60_000 })
}

export function useOnboarding() {
  return useQuery({ queryKey: qk.onboarding, queryFn: onboardingApi.get })
}

/**
 * Whether the signed-in user holds a permission, per /auth/me. Used only to
 * hide actions the backend would refuse; the backend enforces every one.
 */
const noSubscribe = () => () => {}

export function useCan() {
  const { data } = useMe()
  // The server renders without the user; until hydration ends the client must match it.
  const hydrated = useSyncExternalStore(noSubscribe, () => true, () => false)
  const perms = new Set(hydrated ? (data?.permissions ?? []) : [])
  return (permission: string) => perms.has(permission)
}

export const PERM = {
  retailersWrite: "retailers:write",
  retailersCredit: "retailers:credit",
  retailersDelete: "retailers:delete",
  catalogWrite: "catalog:write",
  pricingWrite: "pricing:write",
  inventoryWrite: "inventory:write",
  ordersWrite: "orders:write",
  approvalsDecide: "approvals:decide",
  approvalsRequest: "approvals:request",
  creditRead: "credit:read",
  creditWrite: "credit:write",
  conversationsParticipate: "conversations:participate",
  eventsRead: "events:read",
  distributorManage: "distributor:manage",
  notificationsManage: "notifications:manage",
  notificationsRead: "notifications:read",
} as const
