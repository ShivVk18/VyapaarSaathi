import type { Metadata } from "next"
import { Suspense } from "react"

import { PageSkeleton } from "@/components/common/loading-skeleton"

import { CreditClient } from "./credit-client"

export const metadata: Metadata = { title: "Credit & Payments" }

export default function CreditPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <CreditClient />
    </Suspense>
  )
}
