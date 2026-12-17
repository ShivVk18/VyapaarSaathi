import { api, getPage } from "./client"
import type { Conversation, ConversationEvent, ConversationStatus, Message, OrderDraft } from "./types"

export const conversationsApi = {
  list: (page: number, pageSize: number, status?: ConversationStatus, signal?: AbortSignal) =>
    getPage<Conversation>("/conversations/", page, pageSize, { status, sort: "-last_message_at" }, signal),
  get: (id: string) => api.get<Conversation>(`/conversations/${id}`),
  messages: (id: string, limit = 200) => api.get<Message[]>(`/conversations/${id}/messages`, { limit, order: "asc" }),
  events: (id: string) => api.get<ConversationEvent[]>(`/conversations/${id}/events`),
  drafts: (conversationId: string) => api.get<OrderDraft[]>("/ai/order-drafts", { conversation_id: conversationId, limit: 5 }),
  handoff: (id: string, reason: string) => api.post<Conversation>(`/conversations/${id}/handoff`, { reason }),
  resumeAi: (id: string) => api.post<Conversation>(`/conversations/${id}/resume-ai`),
  close: (id: string) => api.post<Conversation>(`/conversations/${id}/close`),
}
