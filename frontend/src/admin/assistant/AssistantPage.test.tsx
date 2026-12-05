import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../../test/render'
import { AssistantPage } from './AssistantPage'

const ADMIN = { id: 'a1', name: 'Asha Admin', email: 'admin@x.dev', role: 'ADMIN' }
const STATUS = (configured: boolean) => ({
  configured,
  provider: configured ? 'generativelanguage.googleapis.com' : null,
  model: configured ? 'some-flash-model' : null,
  assistants: [
    { id: 'general', title: 'Ask QuickServe', description: '' },
    { id: 'order_support', title: 'Order help', description: '' },
    { id: 'rider_ops', title: 'Rider operations', description: '' },
  ],
})
const EMPTY = {
  generated_at: '2026-12-05T10:00:00Z',
  riders_on_delivery: 0,
  riders_free: 3,
  app_not_reporting: [],
  running_late: [],
  waiting_for_rider: [],
  waiting_for_rider_total: 0,
  open_alerts: { open: 0, still_happening: 0, by_kind: {} },
  needs_attention: 0,
  thresholds: { app_not_reporting_after_minutes: 5, waiting_for_rider_after_minutes: 5, delayed_alert_after_minutes: 10 },
}
const NO_BATCHING = {
  generated_at: '2026-12-05T10:00:00Z',
  settings: {
    max_batch_orders: 2,
    max_batch_orders_now: 2,
    batch_radius_km: 1.5,
    max_extra_minutes: 8,
    max_route_minutes: 45,
    batching_window_seconds: 75,
    enforce_rider_capacity: false,
  },
  riders_free: 0,
  free_by_bag: {},
  waiting_orders: [],
  would_form: [],
  pending_batches: [],
}
const rider = { rider_id: 'r1', rider_code: 'QSR-1004', name: 'Ravi Kumar', is_demo_fleet: false }
const BUSY = {
  ...EMPTY,
  riders_on_delivery: 2,
  riders_free: 0,
  app_not_reporting: [{ ...rider, minutes_since_update: 7, restaurant: 'Sharma Dhaba', picked_up: false, stops_left: 1 }],
  running_late: [{ ...rider, restaurant: 'Sharma Dhaba', late_by_minutes: 12, already_late: true, picked_up: true, stops_left: 2, promised_by: '2026-12-05T09:48:00Z' }],
  waiting_for_rider: [{ order_id: 'abcdef12-0000-0000-0000-000000000000', restaurant: 'Pind Balluchi', waiting_minutes: 8, stage: 'looking_for_rider', turned_down_by: 1 }],
  waiting_for_rider_total: 1,
  open_alerts: { open: 2, still_happening: 1, by_kind: { GPS_LOST: 1, DELAYED: 1 } },
  needs_attention: 3,
}

beforeEach(() => {
  Element.prototype.scrollIntoView = () => Promise.resolve() as unknown as void
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

describe('admin Operations assistant page', () => {
  it('shows what needs attention, from the server, even when AI is not set up', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/ai/insights/riders') return { body: BUSY }
      if (url.pathname === '/api/v1/ai/insights/batching') return { body: NO_BATCHING }
      if (url.pathname === '/api/v1/ai/status') return { body: STATUS(false) }
      return undefined
    })
    renderAt('/admin/assistant', [{ path: '/admin/assistant', element: <AssistantPage /> }])

    const quiet = await screen.findByRole('group', { name: 'App not reporting' })
    expect(within(quiet).getByRole('link', { name: /Ravi Kumar QSR-1004/ })).toHaveAttribute('href', '/admin/riders/r1')
    expect(within(quiet).getByText(/silent 7 min · Sharma Dhaba · not picked up yet/)).toBeInTheDocument()
    expect(within(screen.getByRole('group', { name: 'Running late' })).getByText(/12 min past the promise/)).toBeInTheDocument()
    expect(within(screen.getByRole('group', { name: 'Waiting for a rider' })).getByText(/waiting 8 min · looking for a rider · turned down by 1/)).toBeInTheDocument()
    expect(screen.getByText(/Location lost 1 · Delivery delayed 1 \(1 still happening\)/)).toBeInTheDocument()
    // The chat says it isn't set up; the report above still works.
    const chat = screen.getByRole('region', { name: 'Ask the assistant' })
    expect(await within(chat).findByText(/isn't set up yet/)).toBeInTheDocument()
  })

  it('says when nothing needs attention, and chats with the rider operations assistant', async () => {
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/ai/insights/riders') return { body: EMPTY }
      if (url.pathname === '/api/v1/ai/insights/batching') return { body: NO_BATCHING }
      if (url.pathname === '/api/v1/ai/status') return { body: STATUS(true) }
      if (url.pathname === '/api/v1/ai/chat')
        return {
          body: {
            conversation_id: 'c1',
            run_id: 'r1',
            answer: 'All quiet: 3 riders are free and nothing is late.',
            outcome: 'answered',
            actions: [{ tool: 'rider_exceptions', label: 'Checked what needs attention', status: 'ok' }],
            pending: [],
          },
        }
      return undefined
    })
    renderAt('/admin/assistant', [{ path: '/admin/assistant', element: <AssistantPage /> }])
    expect(await screen.findByText('Nothing needs attention right now.')).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: 'What needs attention right now?' }))
    expect(await screen.findByText('All quiet: 3 riders are free and nothing is late.')).toBeInTheDocument()
    expect(screen.getByText('Checked what needs attention: done')).toBeInTheDocument()
    expect(api.calls.find((c) => c.path === '/api/v1/ai/chat')!.body).toEqual({ message: 'What needs attention right now?', assistant: 'general' })
  })

  it('suspends a rider only after the admin confirms the card', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/ai/insights/riders') return { body: EMPTY }
      if (url.pathname === '/api/v1/ai/insights/batching') return { body: NO_BATCHING }
      if (url.pathname === '/api/v1/ai/status') return { body: STATUS(true) }
      if (url.pathname === '/api/v1/ai/chat')
        return {
          body: {
            conversation_id: 'c1',
            run_id: 'r1',
            answer: 'Suspend Ravi Kumar (QSR-1004)?',
            outcome: 'needs_confirmation',
            actions: [],
            pending: [{ id: 'p1', action: 'suspend_rider', summary: 'Suspend Ravi Kumar (QSR-1004)? Reason recorded: "No-shows"', expires_at: '2026-12-05T10:15:00Z' }],
          },
        }
      if (url.pathname === '/api/v1/ai/confirmations/p1' && request.method === 'POST')
        return {
          body: {
            conversation_id: 'c1',
            run_id: 'r2',
            answer: 'Suspended. They get no new offers.',
            outcome: 'answered',
            actions: [{ tool: 'request_rider_suspension', label: 'Asked to suspend the rider', status: 'ok' }],
            pending: [],
          },
        }
      return undefined
    })
    renderAt('/admin/assistant', [{ path: '/admin/assistant', element: <AssistantPage /> }])
    await userEvent.type(await screen.findByPlaceholderText('Type a message'), 'Suspend QSR-1004, no-shows{Enter}')
    const card = await screen.findByRole('group', { name: 'Needs your confirmation' })
    expect(within(card).getByText(/Reason recorded: "No-shows"/)).toBeInTheDocument()
    expect(api.calls.some((c) => c.path.startsWith('/api/v1/ai/confirmations'))).toBe(false)
    await userEvent.click(within(card).getByRole('button', { name: 'Yes, go ahead' }))
    expect(await screen.findByText('Suspended. They get no new offers.')).toBeInTheDocument()
    expect(screen.getByText('Asked to suspend the rider: done')).toBeInTheDocument()
    expect(api.calls.find((c) => c.path === '/api/v1/ai/confirmations/p1')!.body).toEqual({ approve: true })
  })

  it('shows what dispatch would do with waiting orders', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/ai/insights/riders') return { body: EMPTY }
      if (url.pathname === '/api/v1/ai/status') return { body: STATUS(false) }
      if (url.pathname === '/api/v1/ai/insights/batching')
        return {
          body: {
            ...NO_BATCHING,
            riders_free: 2,
            free_by_bag: { '2': 1, '3': 1 },
            waiting_orders: [
              { order_id: 'o1', ref: '#aaaa1111', restaurant: 'Sharma Dhaba', ready_minutes: 1, due_in_minutes: 30 },
              { order_id: 'o2', ref: '#bbbb2222', restaurant: 'Sharma Dhaba', ready_minutes: 0, due_in_minutes: 32 },
            ],
            would_form: [
              {
                restaurant: 'Sharma Dhaba',
                refs: ['#aaaa1111', '#bbbb2222'],
                order_ids: ['o1', 'o2'],
                route_minutes: 6.4,
                extra_minutes: 2.1,
                goes_now: false,
                why: 'waiting up to 40 s more for a partner',
              },
            ],
            pending_batches: [{ batch_id: 'b1', restaurant: 'Pind Balluchi', orders: 2, waiting_minutes: 4, stage: 'looking_for_rider', turned_down_by: 1 }],
          },
        }
      return undefined
    })
    renderAt('/admin/assistant', [{ path: '/admin/assistant', element: <AssistantPage /> }])
    const trips = await screen.findByRole('group', { name: 'Trips the planner would make' })
    expect(within(trips).getByText('#aaaa1111 + #bbbb2222')).toBeInTheDocument()
    expect(within(trips).getByText('not yet: waiting up to 40 s more for a partner · 6.4 min route')).toBeInTheDocument()
    const pending = screen.getByRole('group', { name: 'Trips waiting for a rider' })
    expect(within(pending).getByText('looking for a rider · 4 min · turned down by 1')).toBeInTheDocument()
    const summary = screen.getByText((_, el) => el?.tagName === 'P' && !!el.textContent?.startsWith('2 ready orders not batched yet'))
    expect(summary).toHaveTextContent('2 ready orders not batched yet · 1 trip waiting for a rider · 2 riders free (bags: 1×2, 1×3)')
    expect(screen.getByText(/Rider capacity is not checked when orders are placed/)).toBeInTheDocument()
  })
})

