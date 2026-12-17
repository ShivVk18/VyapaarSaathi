import { api } from "./client"
import type { LedgerEntry, TransactionType } from "./types"

export const creditApi = {
  ledger: (retailerId: string, limit = 100, transaction_type?: TransactionType) =>
    api.get<LedgerEntry[]>(`/credit-ledger/retailer/${retailerId}`, { limit, transaction_type }),
  record: (body: { retailer_id: string; transaction_type: TransactionType; amount: string; description: string; order_id?: string | null }) =>
    api.post<LedgerEntry>("/credit-ledger/", body),
}
