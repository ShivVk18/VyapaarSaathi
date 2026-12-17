import type { Metadata } from "next"
import { Suspense } from "react"

import { PageSkeleton } from "@/components/common/loading-skeleton"

import { OverviewClient } from "./overview-client"

export const metadata: Metadata = { title: "Dashboard" }

export default function DashboardPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <OverviewClient />
    </Suspense>
  )
}
