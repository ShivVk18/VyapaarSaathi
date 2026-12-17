import type { Metadata } from "next"
import { Suspense } from "react"

import { PageSkeleton } from "@/components/common/loading-skeleton"

import { RetailersClient } from "./retailers-client"

export const metadata: Metadata = { title: "Retailers" }

export default function RetailersPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <RetailersClient />
    </Suspense>
  )
}
