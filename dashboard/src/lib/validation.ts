import { z } from "zod"

/**
 * Indian mobile/landline numbers as typed by staff: "98765 43210",
 * "+91 98765-43210", "09876543210". The backend normalises to E.164 and has
 * the final say (it validates with libphonenumber).
 */
export function normalizeIndianPhone(raw: string): string | null {
  const digits = raw.replace(/[\s\-().]/g, "")
  let national: string
  if (/^\+91\d{10}$/.test(digits)) national = digits.slice(3)
  else if (/^91\d{10}$/.test(digits)) national = digits.slice(2)
  else if (/^0\d{10}$/.test(digits)) national = digits.slice(1)
  else if (/^\d{10}$/.test(digits)) national = digits
  else return null
  // Mobiles start 6-9; landlines (with STD code) start 1-5. Reject 0.
  if (!/^[1-9]/.test(national)) return null
  return `+91${national}`
}

export const indianPhone = z
  .string()
  .trim()
  .min(1, "Phone number is required")
  .refine((v) => normalizeIndianPhone(v) !== null, "Enter a valid Indian phone number, e.g. 98765 43210")
  .transform((v) => normalizeIndianPhone(v) as string)

/** Non-negative money with up to 2 decimals, kept as a string for the API. */
export const money = (label: string) =>
  z
    .string()
    .trim()
    .min(1, `${label} is required`)
    .regex(/^\d{1,12}(\.\d{1,2})?$/, `${label} must be a number with up to 2 decimals`)

export const quantity = (label: string, { allowNegative = false } = {}) =>
  z
    .string()
    .trim()
    .min(1, `${label} is required`)
    .regex(allowNegative ? /^-?\d{1,11}(\.\d{1,3})?$/ : /^\d{1,11}(\.\d{1,3})?$/, `${label} must be a number with up to 3 decimals`)

/** The backend's password policy (it also refuses common passwords and ones containing your name or email). */
export const newPassword = z
  .string()
  .min(12, "Use at least 12 characters")
  .max(128)
  .refine(
    (v) => [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(v)).length >= 3,
    "Mix at least three of: lowercase, uppercase, number, symbol",
  )
