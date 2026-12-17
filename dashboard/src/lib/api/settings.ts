import { api } from "./client"
import type { NotificationItem, NotificationSettings } from "./types"

export const settingsApi = {
  notificationSettings: () => api.get<NotificationSettings>("/notification-settings/"),
  updateNotificationSettings: (body: Partial<NotificationSettings>) =>
    api.put<NotificationSettings>("/notification-settings/", body),
  unreadNotifications: (limit = 10) =>
    api.get<NotificationItem[]>("/notifications/", { audience: "STAFF", unread: true, limit }),
  markRead: (id: string) => api.post<NotificationItem>(`/notifications/${id}/read`),
}
