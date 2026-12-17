import { api, getAll } from "./client"
import type { Category, Product, ProductCreate } from "./types"

export const productsApi = {
  all: (includeInactive = true, signal?: AbortSignal) =>
    getAll<Product>("/products/", { include_inactive: includeInactive }, signal),
  get: (id: string) => api.get<Product>(`/products/${id}`),
  create: (body: ProductCreate) => api.post<Product>("/products/", body),
  update: (id: string, body: Partial<ProductCreate>) => api.patch<Product>(`/products/${id}`, body),
  deactivate: (id: string) => api.delete<void>(`/products/${id}`),
}

export const categoriesApi = {
  all: (includeInactive = true, signal?: AbortSignal) =>
    getAll<Category>("/categories/", { include_inactive: includeInactive }, signal),
  create: (body: { name: string; description?: string | null }) => api.post<Category>("/categories/", body),
  update: (id: string, body: { name?: string; description?: string | null }) =>
    api.patch<Category>(`/categories/${id}`, body),
  deactivate: (id: string) => api.delete<void>(`/categories/${id}`),
}
