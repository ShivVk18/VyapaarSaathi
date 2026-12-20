import { api } from "./client"
import type { Onboarding, OnboardingStep, UnknownSender, WhatsAppChannel } from "./types"

export const onboardingApi = {
  get: () => api.get<Onboarding>("/distributors/me/onboarding"),
  saveStep: (step: OnboardingStep) => api.put<Onboarding>("/distributors/me/onboarding", { step }),
  complete: () => api.post<Onboarding>("/distributors/me/onboarding/complete"),
}

export const whatsappApi = {
  get: () => api.get<WhatsAppChannel>("/distributors/me/whatsapp"),
  request: (phone: string) => api.post<WhatsAppChannel>("/distributors/me/whatsapp/request", { phone }),
  disconnect: () => api.post<WhatsAppChannel>("/distributors/me/whatsapp/disconnect"),
  unknownSenders: () => api.get<UnknownSender[]>("/distributors/me/whatsapp/unknown-senders"),
}
