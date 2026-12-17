import type { Metadata } from "next"
import { Suspense } from "react"

import { PageSkeleton } from "@/components/common/loading-skeleton"

import { ProductsClient } from "./products-client"

export const metadata: Metadata = { title: "Products" }

export default function ProductsPage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <ProductsClient />
    </Suspense>
  )
}
