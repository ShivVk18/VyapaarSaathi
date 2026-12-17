"use client"

import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { useState } from "react"
import { toast } from "sonner"

import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { ApiError, errorMessage, shouldRetry } from "@/lib/api/client"

export function Providers({ children }: { children: React.ReactNode }) {
  const [client] = useState(
    () =>
      new QueryClient({
        queryCache: new QueryCache(),
        mutationCache: new MutationCache({
          onError: (error, _vars, _ctx, mutation) => {
            // Mutations may handle their own errors; otherwise toast here.
            if (mutation.options.meta?.silentError) return
            if (error instanceof ApiError && (error.code === "SESSION_EXPIRED" || error.code === "NOT_AUTHENTICATED")) return // redirecting to login
            toast.error(errorMessage(error))
          },
        }),
        defaultOptions: {
          queries: {
            staleTime: 30_000,
            retry: shouldRetry,
            refetchOnWindowFocus: false,
          },
          mutations: { retry: false },
        },
      }),
  )
  return (
    <QueryClientProvider client={client}>
      <TooltipProvider delayDuration={200}>{children}</TooltipProvider>
      <Toaster position="bottom-right" />
    </QueryClientProvider>
  )
}
