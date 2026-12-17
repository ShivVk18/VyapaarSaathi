import type { Metadata } from "next"
import { Suspense } from "react"

import { PageSkeleton } from "@/components/common/loading-skeleton"

import { ConversationsClient } from "./conversations-client"

export const metadata: Metadata = { title: "Conversations" }

export default function ConversationsPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <ConversationsClient />
    </Suspense>
  )
}
