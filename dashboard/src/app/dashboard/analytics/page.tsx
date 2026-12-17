import type { Metadata } from "next"
import { Suspense } from "react"

import { PageSkeleton } from "@/components/common/loading-skeleton"

import { AnalyticsClient } from "./analytics-client"

export const metadata: Metadata = { title: "Analytics" }

export default function AnalyticsPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <AnalyticsClient />
    </Suspense>
  )
}
