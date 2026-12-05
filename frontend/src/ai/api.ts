/**
 * The AI assistant API (/api/v1/ai/*): status, chat, confirmations, and the
 * admin's request inbox. Types come from the OpenAPI schema.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from '../api/client'
import type { components } from '../api/schema'

export type AssistantId = components['schemas']['ChatIn']['assistant']
export type ChatOut = components['schemas']['ChatOut']
export type Pending = components['schemas']['PendingOut']
export type Action = components['schemas']['ActionOut']
export type Approval = components['schemas']['ApprovalOut']
export type Ticket = components['schemas']['AdminTicketOut']
export type TicketStatus = Ticket['status']
export type Place = { lat: number; lng: number; label: string }
export type RiderOpsReport = components['schemas']['RiderOpsReport']
export type AssistantAction = components['schemas']['AssistantActionOut']
export type StoreInsights = components['schemas']['StoreInsights']
export type BatchingPreview = components['schemas']['BatchingPreview']

/** Is the assistant set up, and which assistants may this account use? */
export function useAiStatus(enabled: boolean) {
  return useQuery({
    queryKey: ['ai', 'status'],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/ai/status', { signal })),
    enabled,
    staleTime: 5 * 60_000,
  })
}

export async function sendMessage(body: {
  message: string
  assistant: AssistantId
  conversation_id?: string
  place?: Place
  order_id?: string
  store_id?: string
}): Promise<ChatOut> {
  return unwrap(await api.POST('/api/v1/ai/chat', { body }))
}

export async function answerConfirmation(id: string, approve: boolean): Promise<ChatOut> {
  return unwrap(await api.POST('/api/v1/ai/confirmations/{approval_id}', { params: { path: { approval_id: id } }, body: { approve } }))
}

// ---------- Admin: what needs attention, and what was done through the assistant ----------

/** The rider exceptions report: computed by the server from the database, no AI involved. */
export function useRiderInsights() {
  return useQuery({
    queryKey: ['ai', 'insights', 'riders'],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/ai/insights/riders', { signal })),
    refetchInterval: 30_000,
  })
}

/** A store's preparation times, sold-out dishes and review complaints (no AI involved). */
export function useStoreInsights(storeId: string, days: 7 | 14 | 30) {
  return useQuery({
    queryKey: ['partner', 'insights', storeId, days],
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/v1/ai/insights/store/{store_id}', { params: { path: { store_id: storeId }, query: { days } }, signal })),
    staleTime: 60_000,
  })
}

/** What's waiting to go out and what the planner would do: the real planner, no writes, no AI. */
export function useBatchingPreview() {
  return useQuery({
    queryKey: ['ai', 'insights', 'batching'],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/ai/insights/batching', { signal })),
    refetchInterval: 20_000,
  })
}

/** Rider actions admins asked for through the assistant, newest first. */
export function useAssistantActions() {
  return useQuery({
    queryKey: ['ai', 'actions'],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/ai/actions', { params: { query: { limit: 20 } }, signal })),
    refetchInterval: 60_000,
  })
}

// ---------- Admin: requests the assistants passed to support ----------

export function useApprovals(status: string | null) {
  return useQuery({
    queryKey: ['ai', 'approvals', status],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/ai/approvals', { params: { query: status ? { status } : {} }, signal })),
    refetchInterval: 30_000,
  })
}

export function useDecide() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, approve, note }: { id: string; approve: boolean; note?: string }) =>
      unwrap(await api.POST('/api/v1/ai/approvals/{approval_id}/decision', { params: { path: { approval_id: id } }, body: { approve, note: note || null } })),
    onSettled: () => qc.invalidateQueries({ queryKey: ['ai', 'approvals'] }),
  })
}

export function useTickets(status: TicketStatus | null) {
  return useQuery({
    queryKey: ['support', 'tickets', status],
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/v1/admin/support/tickets', { params: { query: status ? { status } : {} }, signal })),
    refetchInterval: 30_000,
  })
}

export function useUpdateTicket() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ id, status, note }: { id: string; status: TicketStatus; note?: string }) =>
      unwrap(await api.PATCH('/api/v1/admin/support/tickets/{ticket_id}', { params: { path: { ticket_id: id } }, body: { status, note: note || null } })),
    onSettled: () => qc.invalidateQueries({ queryKey: ['support', 'tickets'] }),
  })
}
