"use client"

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { CheckIcon, PlusIcon } from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { useState } from "react"
import { toast } from "sonner"

import { CategoriesDialog, ProductFormDialog } from "@/app/dashboard/products/product-forms"
import { AdjustStockDialog, TrackStockDialog } from "@/app/dashboard/inventory/inventory-dialogs"
import { RetailerFormDialog } from "@/app/dashboard/retailers/retailer-form"
import { OrderPreferencesForm } from "@/components/business/order-preferences-form"
import { ProfileForm } from "@/components/business/profile-form"
import { WhatsAppConnection } from "@/components/business/whatsapp-connection"
import { Brand } from "@/components/common/auth-card"
import { EmptyState } from "@/components/common/empty-state"
import { ErrorState } from "@/components/common/error-state"
import { TableSkeleton } from "@/components/common/loading-skeleton"
import { Panel } from "@/components/common/panel"
import { StatusBadge } from "@/components/common/status-badge"
import { PERM, useDistributor, useMe, useOnboarding } from "@/components/shell/session"
import { Button } from "@/components/ui/button"
import { useCategories, useProducts, useRetailers } from "@/hooks/use-lookups"
import { logout } from "@/lib/api/auth"
import { inventoryApi } from "@/lib/api/inventory"
import { qk } from "@/lib/api/keys"
import { onboardingApi } from "@/lib/api/onboarding"
import { settingsApi } from "@/lib/api/settings"
import { ONBOARDING_STEPS, type Inventory, type Onboarding, type OnboardingStep, type Product } from "@/lib/api/types"
import { formatINR, formatQty } from "@/lib/format"
import { cn } from "@/lib/utils"

const STEP: Record<OnboardingStep, { label: string; description: string }> = {
  PROFILE: { label: "Business profile", description: "How your business appears. You can change this later in Settings." },
  CONFIGURATION: { label: "Order settings", description: "How quotations, credit and messages work." },
  PRODUCTS: { label: "Products", description: "What you sell, with its SKU, selling unit and base price." },
  INVENTORY: { label: "Stock & prices", description: "Enter opening stock. Quotations use these quantities and prices." },
  RETAILERS: { label: "Retailers", description: "Shops are recognised by their WhatsApp number; other numbers can’t order." },
  WHATSAPP: { label: "WhatsApp", description: "Connect the number your retailers write to. You can finish setup without this." },
  REVIEW: { label: "Finish", description: "Check that everything is in place." },
}

export function OnboardingWizard() {
  const me = useMe()
  const distributor = useDistributor()
  const onboarding = useOnboarding()
  const error = me.error ?? distributor.error ?? onboarding.error
  const qc = useQueryClient()
  const router = useRouter()

  const leave = async () => {
    await logout()
    qc.clear()
    router.replace("/login")
  }

  return (
    <div className="min-h-svh">
      <header className="flex h-14 items-center justify-between gap-3 border-b bg-card px-4 lg:px-6">
        <Brand />
        <div className="flex items-center gap-1">
          <Button variant="ghost" asChild>
            <Link href="/dashboard">Go to dashboard</Link>
          </Button>
          <Button variant="ghost" onClick={leave}>
            Log out
          </Button>
        </div>
      </header>
      <main className="mx-auto w-full max-w-5xl px-4 py-6 lg:px-6">
        {error ? (
          <Panel>
            <ErrorState error={error} onRetry={() => [me, distributor, onboarding].forEach((q) => q.error && q.refetch())} />
          </Panel>
        ) : !me.data || !distributor.data || !onboarding.data ? (
          <Panel>
            <TableSkeleton rows={6} columns={2} />
          </Panel>
        ) : !me.data.permissions.includes(PERM.distributorManage) ? (
          <Panel>
            <EmptyState title="The owner sets up the account" description="Ask the owner of your business to finish the setup." />
          </Panel>
        ) : (
          <>
            <h1 className="font-heading text-[1.75rem] leading-tight font-medium tracking-[-0.02em]">Set up {distributor.data.business_name}</h1>
            <p className="mt-1 mb-5 text-sm text-muted-foreground">Your progress is saved. You can leave and continue any time.</p>
            <Steps onboarding={onboarding.data} />
          </>
        )}
      </main>
    </div>
  )
}

const isDone = (o: Onboarding, step: OnboardingStep, current: OnboardingStep): boolean => {
  if (step === "PRODUCTS" || step === "INVENTORY" || step === "RETAILERS") return !o.missing.includes(step)
  if (step === "WHATSAPP") return o.whatsapp === "CONNECTED"
  if (step === "REVIEW") return o.status === "COMPLETED"
  return o.status === "COMPLETED" || ONBOARDING_STEPS.indexOf(step) < Math.max(ONBOARDING_STEPS.indexOf(o.step), ONBOARDING_STEPS.indexOf(current))
}

function Steps({ onboarding }: { onboarding: Onboarding }) {
  const qc = useQueryClient()
  const [step, setStep] = useState<OnboardingStep>(onboarding.status === "COMPLETED" ? "PROFILE" : onboarding.step)
  const save = useMutation({ mutationFn: onboardingApi.saveStep, onSuccess: (data) => qc.setQueryData(qk.onboarding, data) })
  const go = (next: OnboardingStep) => {
    setStep(next)
    save.mutate(next)
    window.scrollTo({ top: 0 })
  }
  const index = ONBOARDING_STEPS.indexOf(step)
  const next = () => go(ONBOARDING_STEPS[index + 1])

  return (
    <div className="grid items-start gap-5 md:grid-cols-[13rem_minmax(0,1fr)]">
      <nav aria-label="Setup steps" className="min-w-0">
        <ol className="relative flex gap-1 overflow-x-auto md:grid">
          {ONBOARDING_STEPS.map((s, i) => {
            const done = isDone(onboarding, s, step)
            return (
              <li key={s}>
                <button
                  type="button"
                  aria-current={s === step ? "step" : undefined}
                  onClick={() => go(s)}
                  className={cn(
                    "flex h-9 w-full items-center gap-2.5 rounded-md px-2.5 text-sm whitespace-nowrap text-muted-foreground hover:bg-muted",
                    s === step && "bg-accent font-medium text-foreground hover:bg-accent",
                  )}
                >
                  <span
                    className={cn(
                      "flex size-5 shrink-0 items-center justify-center rounded-full border text-[11px]",
                      done && "border-[#cfe5d8] bg-[#e8f3ed] text-[#1f6e4a]",
                    )}
                  >
                    {done ? <CheckIcon className="size-3" /> : i + 1}
                  </span>
                  {STEP[s].label}
                  {done ? <span className="sr-only"> (done)</span> : null}
                </button>
              </li>
            )
          })}
        </ol>
      </nav>
      <Panel title={STEP[step].label} description={STEP[step].description} className="min-w-0">
        {step === "PROFILE" ? <ProfileStep onSaved={next} /> : null}
        {step === "CONFIGURATION" ? <ConfigurationStep onSaved={next} /> : null}
        {step === "PRODUCTS" ? <ProductsStep /> : null}
        {step === "INVENTORY" ? <InventoryStep onProducts={() => go("PRODUCTS")} /> : null}
        {step === "RETAILERS" ? <RetailersStep /> : null}
        {step === "WHATSAPP" ? <WhatsAppConnection /> : null}
        {step === "REVIEW" ? <ReviewStep onboarding={onboarding} go={go} /> : null}
        {step !== "PROFILE" && step !== "CONFIGURATION" && step !== "REVIEW" ? (
          <div className="flex items-center justify-between border-t px-4 py-3">
            <Button variant="ghost" onClick={() => go(ONBOARDING_STEPS[index - 1])}>
              Back
            </Button>
            <Button onClick={next}>{isDone(onboarding, step, step) || (step === "WHATSAPP" && onboarding.whatsapp === "REQUESTED") ? "Continue" : "Skip for now"}</Button>
          </div>
        ) : null}
      </Panel>
    </div>
  )
}

function ProfileStep({ onSaved }: { onSaved: () => void }) {
  const { data } = useDistributor()
  return data ? (
    <ProfileForm distributor={data} submitLabel="Save and continue" onSaved={onSaved}>
      <p className="text-sm text-muted-foreground">Contact number: {data.phone}</p>
    </ProfileForm>
  ) : null
}

function ConfigurationStep({ onSaved }: { onSaved: () => void }) {
  const { data } = useDistributor()
  const settings = useQuery({ queryKey: qk.notificationSettings, queryFn: settingsApi.notificationSettings })
  if (settings.error) return <ErrorState error={settings.error} onRetry={() => settings.refetch()} />
  if (!data || !settings.data) return <TableSkeleton rows={4} columns={2} />
  return <OrderPreferencesForm distributor={data} settings={settings.data} onSaved={onSaved} />
}

function ProductsStep() {
  const products = useProducts()
  const categories = useCategories()
  const [productOpen, setProductOpen] = useState(false)
  const [categoriesOpen, setCategoriesOpen] = useState(false)
  const active = (products.rows ?? []).filter((p) => p.is_active)
  const hasCategory = (categories.rows ?? []).some((c) => c.is_active)
  if (products.error) return <ErrorState error={products.error} onRetry={() => products.refetch()} />
  return (
    <>
      {products.isLoading || categories.isLoading ? (
        <TableSkeleton rows={4} columns={3} />
      ) : !active.length ? (
        <EmptyState
          title={hasCategory ? "Add your first product" : "Start with a category"}
          description={hasCategory ? "For example Parle-G 70g, sold by the packet." : "Products are grouped in categories, for example Biscuits or Soft drinks."}
        />
      ) : (
        <ul className="divide-y">
          {active.map((p) => (
            <li key={p.id} className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm">
              <span className="min-w-0">
                <span className="block truncate font-medium">{p.name}</span>
                <span className="text-xs text-muted-foreground">{p.sku}</span>
              </span>
              <span className="tabular">
                {formatINR(p.base_price)} / {p.unit}
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-2 border-t px-4 py-3">
        <Button variant={hasCategory ? "default" : "outline"} disabled={!hasCategory} onClick={() => setProductOpen(true)}>
          <PlusIcon /> Add product
        </Button>
        <Button variant={hasCategory ? "outline" : "default"} onClick={() => setCategoriesOpen(true)}>
          {hasCategory ? "Manage categories" : "Add category"}
        </Button>
      </div>
      <ProductFormDialog open={productOpen} onOpenChange={setProductOpen} />
      <CategoriesDialog open={categoriesOpen} onOpenChange={setCategoriesOpen} />
    </>
  )
}

function InventoryStep({ onProducts }: { onProducts: () => void }) {
  const products = useProducts()
  const stock = useQuery({ queryKey: qk.inventory, queryFn: ({ signal }) => inventoryApi.all(signal) })
  const [tracking, setTracking] = useState<Product | null>(null)
  const [adjusting, setAdjusting] = useState<{ item: Inventory; product: Product } | null>(null)
  const [pricing, setPricing] = useState<Product | null>(null)
  const error = products.error ?? stock.error
  if (error) return <ErrorState error={error} onRetry={() => [products, stock].forEach((q) => q.error && q.refetch())} />
  if (products.isLoading || stock.isLoading) return <TableSkeleton rows={4} columns={3} />
  const active = (products.rows ?? []).filter((p) => p.is_active)
  if (!active.length) return <EmptyState title="No products yet" description="Add a product first, then its stock." action={<Button onClick={onProducts}>Add products</Button>} />
  const byProduct = new Map((stock.data?.rows ?? []).map((i) => [i.product_id, i]))
  return (
    <>
      <ul className="divide-y">
        {active.map((p) => {
          const item = byProduct.get(p.id)
          return (
            <li key={p.id} className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 text-sm">
              <span className="min-w-0 flex-1">
                <span className="block truncate font-medium">{p.name}</span>
                <span className="text-xs text-muted-foreground">
                  {item ? `${formatQty(item.available_quantity)} ${p.unit} in stock` : "No stock entered"} · {formatINR(p.base_price)} / {p.unit}
                </span>
              </span>
              <span className="flex gap-2">
                <Button size="sm" variant="ghost" onClick={() => setPricing(p)}>
                  Edit price
                </Button>
                <Button size="sm" variant={item ? "outline" : "default"} onClick={() => (item ? setAdjusting({ item, product: p }) : setTracking(p))}>
                  {item ? "Adjust stock" : "Enter stock"}
                </Button>
              </span>
            </li>
          )
        })}
      </ul>
      <p className="border-t px-4 py-3 text-xs text-muted-foreground">Special prices for one shop can be set later: open the retailer on the Retailers page.</p>
      <TrackStockDialog product={tracking} onOpenChange={(o) => !o && setTracking(null)} />
      <AdjustStockDialog item={adjusting?.item ?? null} product={adjusting?.product} onOpenChange={(o) => !o && setAdjusting(null)} />
      <ProductFormDialog open={!!pricing} product={pricing} onOpenChange={(o) => !o && setPricing(null)} />
    </>
  )
}

function RetailersStep() {
  const retailers = useRetailers()
  const [open, setOpen] = useState(false)
  const active = (retailers.rows ?? []).filter((r) => r.is_active)
  if (retailers.error) return <ErrorState error={retailers.error} onRetry={() => retailers.refetch()} />
  return (
    <>
      {retailers.isLoading ? (
        <TableSkeleton rows={4} columns={2} />
      ) : !active.length ? (
        <EmptyState title="No retailers yet" description="Add a shop with the WhatsApp number it will order from." />
      ) : (
        <ul className="divide-y">
          {active.map((r) => (
            <li key={r.id} className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm">
              <span className="min-w-0">
                <span className="block truncate font-medium">{r.name}</span>
                <span className="text-xs text-muted-foreground">{r.phone}</span>
              </span>
              <span className="text-xs text-muted-foreground">Credit limit {formatINR(r.credit_limit)}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="border-t px-4 py-3">
        <Button onClick={() => setOpen(true)}>
          <PlusIcon /> Add retailer
        </Button>
      </div>
      <RetailerFormDialog open={open} onOpenChange={setOpen} />
    </>
  )
}

function ReviewStep({ onboarding: o, go }: { onboarding: Onboarding; go: (s: OnboardingStep) => void }) {
  const qc = useQueryClient()
  const router = useRouter()
  const complete = useMutation({
    mutationFn: onboardingApi.complete,
    onSuccess: (data) => {
      qc.setQueryData(qk.onboarding, data)
      qc.invalidateQueries({ queryKey: qk.distributor })
      toast.success("Setup complete.")
      router.push("/dashboard")
    },
  })
  const rows: { step: OnboardingStep; text: string; ok: boolean; optional?: boolean }[] = [
    { step: "PRODUCTS", text: `${o.products} ${o.products === 1 ? "product" : "products"}`, ok: o.products > 0 },
    { step: "INVENTORY", text: `${o.stocked_products} with stock`, ok: o.stocked_products > 0 },
    { step: "RETAILERS", text: `${o.retailers} ${o.retailers === 1 ? "retailer" : "retailers"}`, ok: o.retailers > 0 },
    { step: "WHATSAPP", text: { CONNECTED: "Connected", REQUESTED: "Waiting for administrator", NOT_CONNECTED: "Not connected", DISABLED: "Disconnected" }[o.whatsapp], ok: o.whatsapp === "CONNECTED", optional: true },
  ]
  return (
    <div className="grid gap-4 p-4">
      <ul className="divide-y rounded-md border">
        {rows.map((r) => (
          <li key={r.step} className="flex items-center justify-between gap-3 px-3 py-2.5 text-sm">
            <span>
              <span className="font-medium">{STEP[r.step].label}</span>
              <span className="block text-xs text-muted-foreground">{r.text}</span>
            </span>
            <span className="flex items-center gap-2">
              <StatusBadge status={r.ok ? "APPROVED" : r.optional ? "INACTIVE" : "PENDING"} label={r.ok ? "Done" : r.optional ? "Later" : "Needed"} />
              {!r.ok ? (
                <Button size="sm" variant="ghost" onClick={() => go(r.step)}>
                  Open
                </Button>
              ) : null}
            </span>
          </li>
        ))}
      </ul>
      {o.whatsapp !== "CONNECTED" ? (
        <p className="text-sm text-muted-foreground">You can finish now. Retailers can order on WhatsApp once your number is connected.</p>
      ) : null}
      {o.status === "COMPLETED" ? (
        <Button className="justify-self-end" asChild>
          <Link href="/dashboard">Go to dashboard</Link>
        </Button>
      ) : (
        <Button className="justify-self-end" disabled={o.missing.length > 0 || complete.isPending} onClick={() => complete.mutate()}>
          {complete.isPending ? "Finishing…" : "Finish setup"}
        </Button>
      )}
    </div>
  )
}
