import type { Metadata } from "next"
import Link from "next/link"

import { AuthCard } from "@/components/common/auth-card"

import { SignupForm } from "./signup-form"

export const metadata: Metadata = { title: "Create an account" }

export default function SignupPage() {
  return (
    <AuthCard
      title="Create your distributor account"
      description="You’ll be the owner. Next, we’ll set up your products, stock and retailers."
      footer={
        <>
          Already have an account?{" "}
          <Link href="/login" className="font-medium text-primary underline-offset-4 hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      <SignupForm />
    </AuthCard>
  )
}
