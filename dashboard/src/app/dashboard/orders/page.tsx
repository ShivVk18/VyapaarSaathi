import type { Metadata } from "next"
import { Suspense } from "react"

import { PageSkeleton } from "@/components/common/loading-skeleton"

import { OrdersClient } from "./orders-client"

export const metadata: Metadata = { title: "Orders" }

export default function OrdersPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <OrdersClient />
    </Suspense>
  )
}
