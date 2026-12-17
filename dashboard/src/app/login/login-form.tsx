"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { AlertCircleIcon } from "lucide-react"
import { useSearchParams } from "next/navigation"
import { useEffect, useState } from "react"
import { useForm } from "react-hook-form"
import { z } from "zod"

import { Field, fieldA11y } from "@/components/common/form-dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { login } from "@/lib/api/auth"
import { errorMessage } from "@/lib/api/client"

const schema = z.object({
  distributor_id: z.string().trim().uuid("Distributor ID is the UUID from your onboarding (e.g. 3f2b…-…)"),
  email: z.string().trim().email("Enter a valid email address"),
  password: z.string().min(1, "Password is required"),
})
type Values = z.infer<typeof schema>

// The distributor ID is an identifier, not a secret; remembering it saves retyping.
const REMEMBER_KEY = "vs.distributor_id"

function safeNext(next: string | null): string {
  return next && next.startsWith("/dashboard") && !next.startsWith("//") ? next : "/dashboard"
}

export function LoginForm() {
  const params = useSearchParams()
  const expired = params.get("expired") === "1"
  const [formError, setFormError] = useState<string | null>(null)
  const {
    register,
    handleSubmit,
    setValue,
    formState: { errors, isSubmitting },
  } = useForm<Values>({ resolver: zodResolver(schema), defaultValues: { distributor_id: "", email: "", password: "" } })

  useEffect(() => {
    const saved = window.localStorage.getItem(REMEMBER_KEY)
    if (saved) setValue("distributor_id", saved)
  }, [setValue])

  const onSubmit = handleSubmit(async (values) => {
    setFormError(null)
    try {
      await login(values)
      window.localStorage.setItem(REMEMBER_KEY, values.distributor_id)
      window.location.assign(safeNext(params.get("next")))
    } catch (err) {
      setFormError(errorMessage(err))
    }
  })

  return (
    <form onSubmit={onSubmit} noValidate className="mt-6 grid gap-4">
      {expired && !formError ? (
        <p role="status" className="rounded-md border border-[#f0dfba] bg-[#fbf3e4] px-3 py-2 text-sm text-[#8f6516]">
          Your session expired. Please sign in again.
        </p>
      ) : null}
      {formError ? (
        <p role="alert" className="flex items-start gap-2 rounded-md border border-[#f1d0d0] bg-[#faeaea] px-3 py-2 text-sm text-[#a83c3c]">
          <AlertCircleIcon className="mt-0.5 size-4 shrink-0" />
          {formError}
        </p>
      ) : null}
      <Field id="distributor_id" label="Distributor ID" error={errors.distributor_id?.message} hint="Shown when your distributor account was created.">
        <Input {...fieldA11y("distributor_id", errors.distributor_id?.message)} autoComplete="organization" spellCheck={false} {...register("distributor_id")} />
      </Field>
      <Field id="email" label="Email" error={errors.email?.message}>
        <Input {...fieldA11y("email", errors.email?.message)} type="email" autoComplete="username" {...register("email")} />
      </Field>
      <Field id="password" label="Password" error={errors.password?.message}>
        <Input {...fieldA11y("password", errors.password?.message)} type="password" autoComplete="current-password" {...register("password")} />
      </Field>
      <Button type="submit" size="lg" disabled={isSubmitting} className="mt-1">
        {isSubmitting ? "Signing in…" : "Sign in"}
      </Button>
    </form>
  )
}
