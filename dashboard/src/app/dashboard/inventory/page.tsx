import type { Metadata } from "next"
import { Suspense } from "react"

import { PageSkeleton } from "@/components/common/loading-skeleton"

import { InventoryClient } from "./inventory-client"

export const metadata: Metadata = { title: "Inventory" }

export default function InventoryPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <InventoryClient />
    </Suspense>
  )
}
