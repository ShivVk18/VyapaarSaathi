"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useSearchParams } from "next/navigation"
import { useState } from "react"
import { useForm } from "react-hook-form"
import { z } from "zod"

import { FormError } from "@/components/common/auth-card"
import { Field, fieldA11y } from "@/components/common/form-dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { login } from "@/lib/api/auth"
import { ApiError, errorMessage } from "@/lib/api/client"

const schema = z.object({
  email: z.string().trim().email("Enter a valid email address"),
  password: z.string().min(1, "Password is required"),
})
type Values = z.infer<typeof schema>
type Account = { distributor_id: string; business_name: string }

function safeNext(next: string | null): string {
  return next && /^\/(dashboard|onboarding)(?![^/?#])/.test(next) ? next : "/dashboard"
}

export function LoginForm() {
  const params = useSearchParams()
  const expired = params.get("expired") === "1"
  const [formError, setFormError] = useState<string | null>(null)
  // Set when this email and password fit more than one business.
  const [accounts, setAccounts] = useState<Account[]>([])
  const [showHelp, setShowHelp] = useState(false)
  const {
    register,
    handleSubmit,
    formState: { errors, isSubmitting },
  } = useForm<Values>({ resolver: zodResolver(schema), defaultValues: { email: "", password: "" } })

  const signIn = (distributor_id?: string) =>
    handleSubmit(async (values) => {
      setFormError(null)
      try {
        await login({ ...values, distributor_id })
        window.location.assign(safeNext(params.get("next")))
      } catch (err) {
        if (err instanceof ApiError && err.code === "ACCOUNT_CHOICE_REQUIRED") setAccounts(err.details.accounts as Account[])
        else {
          setAccounts([])
          setFormError(errorMessage(err))
        }
      }
    })

  return (
    <form onSubmit={signIn()} noValidate className="mt-6 grid gap-4">
      {expired && !formError ? (
        <p role="status" className="rounded-md border border-[#f0dfba] bg-[#fbf3e4] px-3 py-2 text-sm text-[#8f6516]">
          Your session expired. Please sign in again.
        </p>
      ) : null}
      {formError ? <FormError>{formError}</FormError> : null}
      <Field id="email" label="Email" error={errors.email?.message}>
        <Input {...fieldA11y("email", errors.email?.message)} type="email" autoComplete="username" {...register("email", { onChange: () => setAccounts([]) })} />
      </Field>
      <Field id="password" label="Password" error={errors.password?.message}>
        <Input {...fieldA11y("password", errors.password?.message)} type="password" autoComplete="current-password" {...register("password")} />
      </Field>
      {accounts.length ? (
        <div role="group" aria-label="Choose a business" className="grid gap-2 rounded-md border p-3">
          <p className="text-sm font-medium">This email belongs to several businesses. Choose one:</p>
          {accounts.map((a) => (
            <Button key={a.distributor_id} type="button" variant="outline" disabled={isSubmitting} onClick={signIn(a.distributor_id)}>
              {a.business_name}
            </Button>
          ))}
        </div>
      ) : (
        <Button type="submit" size="lg" disabled={isSubmitting} className="mt-1">
          {isSubmitting ? "Signing in…" : "Sign in"}
        </Button>
      )}
      <div className="text-center">
        <button type="button" aria-expanded={showHelp} onClick={() => setShowHelp(!showHelp)} className="text-sm text-muted-foreground underline-offset-4 hover:underline">
          Forgot your password?
        </button>
        {showHelp ? (
          <p className="mt-2 rounded-md bg-muted px-3 py-2 text-left text-sm text-muted-foreground">
            Password reset by email isn’t available yet. Contact your VyapaarSaathi administrator to get access again.
          </p>
        ) : null}
      </div>
    </form>
  )
}
