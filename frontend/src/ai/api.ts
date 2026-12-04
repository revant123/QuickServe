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
}): Promise<ChatOut> {
  return unwrap(await api.POST('/api/v1/ai/chat', { body }))
}

export async function answerConfirmation(id: string, approve: boolean): Promise<ChatOut> {
  return unwrap(await api.POST('/api/v1/ai/confirmations/{approval_id}', { params: { path: { approval_id: id } }, body: { approve } }))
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
