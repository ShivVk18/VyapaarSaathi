"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useRouter } from "next/navigation"
import { useState } from "react"
import { useForm } from "react-hook-form"
import { z } from "zod"

import { FormError } from "@/components/common/auth-card"
import { Field, fieldA11y } from "@/components/common/form-dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { register as createAccount } from "@/lib/api/auth"
import { ApiError, errorMessage } from "@/lib/api/client"
import { indianPhone, newPassword } from "@/lib/validation"

const schema = z
  .object({
    name: z.string().trim().min(1, "Your name is required").max(150),
    business_name: z.string().trim().min(1, "Business name is required").max(200),
    email: z.string().trim().email("Enter a valid email address").max(255),
    phone: indianPhone,
    password: newPassword,
    confirm: z.string().min(1, "Enter the password again"),
  })
  .refine((v) => v.password === v.confirm, { path: ["confirm"], message: "Passwords don’t match" })
type In = z.input<typeof schema>
type Out = z.output<typeof schema>

const FIELD_OF_CODE: Record<string, "email" | "phone" | "password"> = {
  EMAIL_TAKEN: "email",
  PHONE_TAKEN: "phone",
  INVALID_PHONE: "phone",
  WEAK_PASSWORD: "password",
}

export function SignupForm() {
  const router = useRouter()
  const [formError, setFormError] = useState<string | null>(null)
  const {
    register,
    handleSubmit,
    setError,
    formState: { errors: e, isSubmitting },
  } = useForm<In, unknown, Out>({
    resolver: zodResolver(schema),
    defaultValues: { name: "", business_name: "", email: "", phone: "", password: "", confirm: "" },
  })

  const onSubmit = handleSubmit(async (v) => {
    setFormError(null)
    try {
      await createAccount({ name: v.name, business_name: v.business_name, email: v.email, phone: v.phone, password: v.password })
      router.replace("/onboarding")
    } catch (err) {
      const field: string | undefined = err instanceof ApiError ? (FIELD_OF_CODE[err.code] ?? err.fieldErrors[0]?.field) : undefined
      if (field === "name" || field === "business_name" || field === "email" || field === "phone" || field === "password") {
        const reasons = err instanceof ApiError && Array.isArray(err.details.reasons) ? `: it ${(err.details.reasons as string[]).join("; ")}` : ""
        const message = err instanceof ApiError && err.fieldErrors.length ? "The server rejected this value. Check it and try again." : errorMessage(err)
        setError(field, { message: `${message}${reasons}` }, { shouldFocus: true })
      } else setFormError(errorMessage(err))
    }
  })

  return (
    <form onSubmit={onSubmit} noValidate className="mt-6 grid gap-4">
      {formError ? <FormError>{formError}</FormError> : null}
      <Field id="su-name" label="Your full name" error={e.name?.message}>
        <Input {...fieldA11y("su-name", e.name?.message)} autoComplete="name" {...register("name")} />
      </Field>
      <Field id="su-business_name" label="Business name" error={e.business_name?.message}>
        <Input {...fieldA11y("su-business_name", e.business_name?.message)} autoComplete="organization" {...register("business_name")} />
      </Field>
      <Field id="su-email" label="Business email" error={e.email?.message} hint="You’ll sign in with this.">
        <Input {...fieldA11y("su-email", e.email?.message)} type="email" autoComplete="email" {...register("email")} />
      </Field>
      <Field id="su-phone" label="Business phone" error={e.phone?.message} hint="10-digit Indian number.">
        <Input {...fieldA11y("su-phone", e.phone?.message)} type="tel" inputMode="tel" autoComplete="tel" placeholder="98765 43210" {...register("phone")} />
      </Field>
      <Field id="su-password" label="Password" error={e.password?.message} hint="At least 12 characters, with three of: lowercase, uppercase, number, symbol.">
        <Input {...fieldA11y("su-password", e.password?.message)} type="password" autoComplete="new-password" {...register("password")} />
      </Field>
      <Field id="su-confirm" label="Confirm password" error={e.confirm?.message}>
        <Input {...fieldA11y("su-confirm", e.confirm?.message)} type="password" autoComplete="new-password" {...register("confirm")} />
      </Field>
      <Button type="submit" size="lg" disabled={isSubmitting} className="mt-1">
        {isSubmitting ? "Creating account…" : "Create account"}
      </Button>
    </form>
  )
}
