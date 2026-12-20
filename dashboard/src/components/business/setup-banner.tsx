"use client"

import Link from "next/link"

import { PERM, useCan, useOnboarding } from "@/components/shell/session"
import { Button } from "@/components/ui/button"

const TODO = { PRODUCTS: "a product", INVENTORY: "stock", RETAILERS: "a retailer" } as const

/** On the dashboard until the owner has completed the setup. */
export function SetupBanner() {
  const can = useCan()
  const { data } = useOnboarding()
  if (!data || data.status === "COMPLETED" || !can(PERM.distributorManage)) return null
  const todo = data.missing.map((m) => TODO[m])
  return (
    <section aria-label="Account setup" className="flex flex-col gap-3 rounded-lg border border-[#f0d9cc] bg-accent px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
      <div>
        <p className="text-sm font-semibold">Finish setting up your account</p>
        <p className="text-sm text-muted-foreground">
          {todo.length ? `Still to add: ${todo.join(", ")}.` : "Everything essential is in place. Review it to finish."}
        </p>
      </div>
      <Button asChild className="shrink-0">
        <Link href="/onboarding">{data.status === "NOT_STARTED" ? "Start setup" : "Continue setup"}</Link>
      </Button>
    </section>
  )
}
