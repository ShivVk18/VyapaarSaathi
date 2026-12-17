import type { Metadata } from "next"
import { Suspense } from "react"

import { PageSkeleton } from "@/components/common/loading-skeleton"

import { ApprovalsClient } from "./approvals-client"

export const metadata: Metadata = { title: "Approvals" }

export default function ApprovalsPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <ApprovalsClient />
    </Suspense>
  )
}
