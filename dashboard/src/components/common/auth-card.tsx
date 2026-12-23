import { AlertCircleIcon } from "lucide-react"
import Link from "next/link"

export function Brand() {
  return (
    <Link href="/" className="inline-flex rounded-md font-heading text-2xl font-medium tracking-[-0.015em]">
      VyapaarSaathi
    </Link>
  )
}

/** The centred card of the signed-out pages. */
export function AuthCard({ title, description, children, footer }: { title: string; description: string; children: React.ReactNode; footer: React.ReactNode }) {
  return (
    <div className="flex min-h-svh items-center justify-center px-4 py-10">
      <div className="w-full max-w-sm">
        <div className="mb-6">
          <Brand />
        </div>
        <div className="rounded-lg border bg-card p-6">
          <h1 className="font-heading text-2xl font-medium tracking-[-0.015em]">{title}</h1>
          <p className="mt-1 text-sm text-muted-foreground">{description}</p>
          {children}
        </div>
        <p className="mt-4 text-center text-sm text-muted-foreground">{footer}</p>
      </div>
    </div>
  )
}

export function FormError({ children }: { children: React.ReactNode }) {
  return (
    <p role="alert" className="flex items-start gap-2 rounded-md border border-[#f1d0d0] bg-[#faeaea] px-3 py-2 text-sm text-[#a83c3c]">
      <AlertCircleIcon className="mt-0.5 size-4 shrink-0" />
      <span>{children}</span>
    </p>
  )
}
