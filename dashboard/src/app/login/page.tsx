import type { Metadata } from "next"
import Link from "next/link"
import { Suspense } from "react"

import { AuthCard } from "@/components/common/auth-card"

import { LoginForm } from "./login-form"

export const metadata: Metadata = { title: "Sign in" }

export default function LoginPage() {
  return (
    <AuthCard
      title="Sign in"
      description="Use your business email and password."
      footer={
        <>
          New distributor?{" "}
          <Link href="/signup" className="font-medium text-primary underline-offset-4 hover:underline">
            Create an account
          </Link>
        </>
      }
    >
      <Suspense fallback={<div className="mt-6 h-64" />}>
        <LoginForm />
      </Suspense>
    </AuthCard>
  )
}
