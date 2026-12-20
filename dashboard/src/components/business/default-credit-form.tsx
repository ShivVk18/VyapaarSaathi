"use client"

import { zodResolver } from "@hookform/resolvers/zod"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useForm } from "react-hook-form"
import { toast } from "sonner"
import { z } from "zod"

import { Field, fieldA11y } from "@/components/common/form-dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { authApi } from "@/lib/api/auth"
import { qk } from "@/lib/api/keys"
import type { Distributor } from "@/lib/api/types"
import { money } from "@/lib/validation"

const schema = z.object({ default_credit_limit: money("Credit limit") })

export function DefaultCreditForm({ distributor, editable }: { distributor: Distributor; editable: boolean }) {
  const qc = useQueryClient()
  const form = useForm<z.infer<typeof schema>>({
    resolver: zodResolver(schema),
    values: { default_credit_limit: String(Number(distributor.default_credit_limit)) },
  })
  const save = useMutation({
    mutationFn: (v: z.infer<typeof schema>) => authApi.updateDistributor(v),
    onSuccess: (data) => {
      qc.setQueryData(qk.distributor, data)
      toast.success("Default credit limit saved.")
    },
  })
  const error = form.formState.errors.default_credit_limit?.message
  return (
    <form onSubmit={form.handleSubmit((v) => save.mutate(v))} noValidate className="grid gap-3 p-4">
      <Field id="dcl" label="Default credit limit for new retailers (₹)" error={error} hint="You can change it for each retailer. Orders above a retailer’s limit wait for your approval; 0 means no credit.">
        <Input {...fieldA11y("dcl", error)} inputMode="decimal" disabled={!editable} {...form.register("default_credit_limit")} />
      </Field>
      {editable ? (
        <Button type="submit" variant="outline" className="justify-self-start" disabled={save.isPending || !form.formState.isDirty}>
          {save.isPending ? "Saving…" : "Save limit"}
        </Button>
      ) : null}
    </form>
  )
}
