import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo } from 'react'
import { api, tokenStore, unwrap, type Schemas } from '../../api/client'

export type OwnerRow = Schemas['OwnerRow']
export type OwnerDetail = Schemas['OwnerDetail']
export type OwnerStatus = Schemas['OwnerAccountStatus']
export type OwnerSort = Schemas['OwnerSort']
export type StoreRow = Schemas['StoreRow']
export type AssignedStore = Schemas['AssignedStore']
export type PerformanceReport = Schemas['PerformanceReport']
export type StorePerformance = Schemas['StorePerformance']
export type AssignmentAction = Schemas['AssignmentAction']

export const STATUS_LABEL: Record<OwnerStatus, string> = { ACTIVE: 'Active', SUSPENDED: 'Suspended', DEACTIVATED: 'Deactivated' }
export const ACTION_LABEL: Record<AssignmentAction, string> = {
  ASSIGNED: 'Assigned',
  REMOVED: 'Removed',
  PRIMARY_SET: 'Made primary',
  PRIMARY_UNSET: 'No longer primary',
}

/** Which status changes the admin can make from each status (mirrors the server). */
export function nextStatuses(s: OwnerStatus): OwnerStatus[] {
  if (s === 'ACTIVE') return ['SUSPENDED', 'DEACTIVATED']
  if (s === 'SUSPENDED') return ['ACTIVE', 'DEACTIVATED']
  return ['ACTIVE']
}

export const STATUS_VERB: Record<OwnerStatus, string> = { ACTIVE: 'Reactivate', SUSPENDED: 'Suspend', DEACTIVATED: 'Deactivate' }

export type OwnerQuery = { q: string; status: OwnerStatus | null; sort: OwnerSort; page: number }

export function useOwnerSummary() {
  return useQuery({
    queryKey: ['admin', 'store-owners', 'summary'],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/admin/store-owners/summary', { signal })),
  })
}

export function useOwners(f: OwnerQuery, pageSize = 20) {
  return useQuery({
    queryKey: ['admin', 'store-owners', 'list', f, pageSize],
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/v1/admin/store-owners', {
          params: { query: { q: f.q || undefined, status: f.status ?? undefined, sort: f.sort, page: f.page, page_size: pageSize } },
          signal,
        }),
      ),
    placeholderData: keepPreviousData,
  })
}

export function useOwner(userId: string) {
  return useQuery({
    queryKey: ['admin', 'store-owners', 'one', userId],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/admin/store-owners/{user_id}', { params: { path: { user_id: userId } }, signal })),
  })
}

export function useStores(f: { q: string; attentionOnly: boolean; page: number }) {
  return useQuery({
    queryKey: ['admin', 'store-owners', 'stores', f],
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/v1/admin/stores', {
          params: { query: { q: f.q || undefined, attention_only: f.attentionOnly, page: f.page, page_size: 50 } },
          signal,
        }),
      ),
    placeholderData: keepPreviousData,
  })
}

export function useOwnerPerformance(userId: string, days: number) {
  return useQuery({
    queryKey: ['admin', 'store-owners', 'performance', userId, days],
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/v1/admin/store-owners/{user_id}/performance', { params: { path: { user_id: userId }, query: { days } }, signal })),
  })
}

/** Every change on these screens refreshes everything under admin/store-owners. */
function useRefresh() {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries({ queryKey: ['admin', 'store-owners'] })
}

export function useCreateOwner() {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async (body: Schemas['OwnerCreateIn']) => unwrap(await api.POST('/api/v1/admin/store-owners', { body })),
    onSuccess: refresh,
  })
}

export function useConvertCustomer() {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async (body: Schemas['OwnerConvertIn']) => unwrap(await api.POST('/api/v1/admin/store-owners/convert', { body })),
    onSuccess: refresh,
  })
}

export function useOwnerStatus(userId: string) {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async (body: Schemas['OwnerStatusIn']) =>
      unwrap(await api.POST('/api/v1/admin/store-owners/{user_id}/status', { params: { path: { user_id: userId } }, body })),
    onSuccess: refresh,
  })
}

export function useAssign() {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async ({ userId, storeIds, asPrimary }: { userId: string; storeIds: string[]; asPrimary: boolean }) =>
      unwrap(
        await api.POST('/api/v1/admin/store-owners/{user_id}/stores', {
          params: { path: { user_id: userId } },
          body: { store_ids: storeIds, as_primary: asPrimary },
        }),
      ),
    onSuccess: refresh,
  })
}

export function useUnassign() {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async ({ userId, storeId, newPrimaryId }: { userId: string; storeId: string; newPrimaryId?: string }) =>
      unwrap(
        await api.DELETE('/api/v1/admin/store-owners/{user_id}/stores/{store_id}', {
          params: { path: { user_id: userId, store_id: storeId }, query: { new_primary_id: newPrimaryId } },
        }),
      ),
    onSuccess: refresh,
  })
}

export function useSetPrimary() {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async ({ storeId, managerId }: { storeId: string; managerId: string }) =>
      unwrap(await api.POST('/api/v1/admin/stores/{store_id}/primary', { params: { path: { store_id: storeId } }, body: { manager_id: managerId } })),
    onSuccess: refresh,
  })
}

export function useReassign() {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: async ({ storeId, fromId, toId }: { storeId: string; fromId: string; toId: string }) =>
      unwrap(
        await api.POST('/api/v1/admin/stores/{store_id}/reassign', {
          params: { path: { store_id: storeId } },
          body: { from_manager_id: fromId, to_manager_id: toId },
        }),
      ),
    onSuccess: refresh,
  })
}

// ---------- profile pictures (multipart up, an authorized blob down) ----------

async function call(path: string, init: RequestInit): Promise<Response> {
  const token = tokenStore.get()
  const r = await fetch(path, { ...init, headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), ...init.headers } })
  if (!r.ok && r.status !== 404) {
    const detail = await r.json().then((b) => (typeof b?.detail === 'string' ? b.detail : null)).catch(() => null)
    throw new Error(detail ?? `Request failed (${r.status})`)
  }
  return r
}

export function useAvatarUpload(uploadPath: string) {
  const refresh = useRefresh()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (file: File | null) => {
      if (file === null) return void (await call(uploadPath, { method: 'DELETE' }))
      const form = new FormData()
      form.append('file', file)
      await call(uploadPath, { method: 'PUT', body: form })
    },
    onSuccess: () => {
      void refresh()
      void queryClient.invalidateQueries({ queryKey: ['avatar'] })
    },
  })
}

/** The picture as a blob: URL (an <img> can't send the login token itself). */
export function useAvatarUrl(userId: string, has: boolean): string | null {
  const q = useQuery({
    queryKey: ['avatar', userId, has],
    enabled: has,
    queryFn: async () => {
      const r = await call(`/api/v1/store-owners/${userId}/avatar`, {})
      return r.ok ? r.blob() : null
    },
    staleTime: 60_000,
  })
  const url = useMemo(() => (q.data ? URL.createObjectURL(q.data) : null), [q.data])
  useEffect(() => () => void (url && URL.revokeObjectURL(url)), [url])
  return has ? url : null
}

export const day = (iso: string) => new Date(iso).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' })
export const when = (iso: string) => new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })
