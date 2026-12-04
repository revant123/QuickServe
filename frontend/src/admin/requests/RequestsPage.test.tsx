import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../../test/render'
import { RequestsPage } from './RequestsPage'

const ADMIN = { id: 'a1', name: 'Asha Admin', email: 'admin@x.dev', role: 'ADMIN' }
const approval = (over: object = {}) => ({
  id: 'ap1',
  action: 'cancel_order',
  status: 'PENDING',
  summary: "Cancel order from Sharma Dhaba (₹318.00, status ACCEPTED) at the customer's request",
  reason: "It's taking too long",
  requested_by: 'c1',
  requester_name: 'Arushi',
  requesting_agent: 'order_support',
  entity_type: 'order',
  entity_id: 'a1b2c3d4-0000-0000-0000-000000000000',
  decided_by: null,
  decided_at: null,
  decision_note: null,
  executed_at: null,
  result: null,
  expires_at: '2026-12-05T13:00:00Z',
  created_at: '2026-12-04T13:00:00Z',
  ...over,
})
const ticket = {
  id: 't1',
  order_id: 'a1b2c3d4-0000-0000-0000-000000000000',
  category: 'REFUND',
  status: 'OPEN',
  description: 'Paneer was cold',
  source: 'ai_assistant',
  resolution_note: null,
  created_at: '2026-12-04T13:00:00Z',
  updated_at: '2026-12-04T13:00:00Z',
  customer_id: 'c1',
  customer_name: 'Arushi',
  restaurant_name: 'Sharma Dhaba',
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

describe('admin Requests page', () => {
  it('approves a cancellation request with a note, and resolves a ticket', async () => {
    let decided = false
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/ai/approvals') return { body: decided && url.searchParams.get('status') === 'PENDING' ? [] : [approval()] }
      if (url.pathname === '/api/v1/ai/approvals/ap1/decision' && request.method === 'POST') {
        decided = true
        return { body: approval({ status: 'EXECUTED' }) }
      }
      if (url.pathname === '/api/v1/admin/support/tickets') return { body: [ticket] }
      if (url.pathname === '/api/v1/admin/support/tickets/t1' && request.method === 'PATCH') return { body: { ...ticket, status: 'RESOLVED' } }
      if (url.pathname === '/api/v1/ai/actions') return { body: [] }
      return undefined
    })
    renderAt('/admin/requests', [{ path: '/admin/requests', element: <RequestsPage /> }])

    const card = (await screen.findByText(/Cancel order from Sharma Dhaba/)).closest('li')!
    expect(within(card).getByText('Waiting')).toBeInTheDocument()
    expect(within(card).getByText(/Their reason: “It's taking too long”/)).toBeInTheDocument()
    await userEvent.click(within(card).getByRole('button', { name: 'Approve' }))
    const dialog = await screen.findByRole('dialog', { name: 'Approve the cancellation?' })
    await userEvent.type(within(dialog).getByLabelText(/Note for the customer/), 'Kitchen is running late')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve and cancel' }))
    expect(await screen.findByText('Nothing waiting for a decision.')).toBeInTheDocument()
    expect(api.calls.find((c) => c.path === '/api/v1/ai/approvals/ap1/decision')!.body).toEqual({ approve: true, note: 'Kitchen is running late' })

    const tcard = screen.getByText('Paneer was cold').closest('li')!
    expect(within(tcard).getByText('From the assistant')).toBeInTheDocument()
    await userEvent.click(within(tcard).getByRole('button', { name: 'Mark resolved' }))
    const tdialog = await screen.findByRole('dialog')
    await userEvent.type(within(tdialog).getByLabelText(/What was done/), 'Refunded by support')
    await userEvent.click(within(tdialog).getByRole('button', { name: 'Save' }))
    await screen.findByText('Paneer was cold')
    expect(api.calls.find((c) => c.path === '/api/v1/admin/support/tickets/t1')!.body).toEqual({ status: 'RESOLVED', note: 'Refunded by support' })
  })

  it('shows a decided request with what happened', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/ai/approvals')
        return { body: [approval({ status: 'FAILED', decided_at: '2026-12-04T14:00:00Z', result: "A READY order can't move to CANCELLED" })] }
      if (url.pathname === '/api/v1/admin/support/tickets') return { body: [] }
      if (url.pathname === '/api/v1/ai/actions') return { body: [] }
      return undefined
    })
    renderAt('/admin/requests', [{ path: '/admin/requests', element: <RequestsPage /> }])
    const card = (await screen.findByText(/Cancel order from Sharma Dhaba/)).closest('li')!
    expect(within(card).getByText("Couldn't be done")).toBeInTheDocument()
    expect(within(card).getByText(/A READY order can't move to CANCELLED/)).toBeInTheDocument()
    expect(within(card).queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument()
  })

  it('lists rider actions admins confirmed in the operations assistant', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/ai/approvals') return { body: [] }
      if (url.pathname === '/api/v1/admin/support/tickets') return { body: [] }
      if (url.pathname === '/api/v1/ai/actions')
        return {
          body: [
            {
              id: 'x1',
              action: 'suspend_rider',
              status: 'EXECUTED',
              summary: 'Suspend Ravi Kumar (QSR-1004)? Reason recorded: "No-shows"',
              reason: 'No-shows',
              requested_by: 'a1',
              requester_name: 'Asha Admin',
              entity_id: 'r1',
              decided_at: '2026-12-05T10:01:00Z',
              executed_at: '2026-12-05T10:01:00Z',
              result: 'Done',
              created_at: '2026-12-05T10:00:00Z',
            },
          ],
        }
      return undefined
    })
    renderAt('/admin/requests', [{ path: '/admin/requests', element: <RequestsPage /> }])
    const list = await screen.findByRole('list', { name: 'Rider actions' })
    expect(within(list).getByText('Suspend rider')).toBeInTheDocument()
    expect(within(list).getByText('Done', { selector: '.badge' })).toBeInTheDocument()
    expect(within(list).getByText(/Reason recorded: "No-shows"/)).toBeInTheDocument()
    expect(within(list).getByRole('link', { name: 'rider profile' })).toHaveAttribute('href', '/admin/riders/r1')
  })

  it("shows a store owner's kitchen-limit request and approves it", async () => {
    let decided = false
    const request = approval({
      id: 'ap2',
      action: 'kitchen_capacity',
      summary: "Change Sharma Dhaba's kitchen limit from 10 to 12 orders per slot, at the store owner's request",
      reason: 'Two new cooks start Monday',
      requester_name: 'Demo Owner',
      requesting_agent: 'store_manager',
      entity_type: 'restaurant',
    })
    const api = fakeApi((url, req) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/ai/approvals') return { body: decided ? [] : [request] }
      if (url.pathname === '/api/v1/ai/approvals/ap2/decision' && req.method === 'POST') {
        decided = true
        return { body: { ...request, status: 'EXECUTED', result: 'Kitchen limit set to 12 orders per slot.' } }
      }
      if (url.pathname === '/api/v1/admin/support/tickets') return { body: [] }
      if (url.pathname === '/api/v1/ai/actions') return { body: [] }
      return undefined
    })
    renderAt('/admin/requests', [{ path: '/admin/requests', element: <RequestsPage /> }])
    const card = (await screen.findByText(/kitchen limit from 10 to 12/)).closest('li')!
    expect(within(card).getByText('Kitchen limit')).toBeInTheDocument()
    expect(within(card).getByText(/Store owner:/)).toHaveTextContent('Store owner: Demo Owner · via the store assistant')
    await userEvent.click(within(card).getByRole('button', { name: 'Approve' }))
    const dialog = await screen.findByRole('dialog', { name: 'Approve the new kitchen limit?' })
    expect(within(dialog).getByLabelText('Note for the store owner (optional)')).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Approve' }))
    expect(await screen.findByText('Nothing waiting for a decision.')).toBeInTheDocument()
    expect(api.calls.find((c) => c.path === '/api/v1/ai/approvals/ap2/decision')!.body).toEqual({ approve: true, note: null })
  })
})

