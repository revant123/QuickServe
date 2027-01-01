import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../test/render'
import { OrdersPage } from './OrdersPage'

const CUSTOMER = { id: 'c1', name: 'Asha', email: 'asha@x.dev', role: 'CUSTOMER' }

beforeEach(() => {
  Element.prototype.scrollIntoView = () => Promise.resolve() as unknown as void
  localStorage.clear()
  sessionStorage.clear()
})

describe('My orders', () => {
  it('offers the general assistant to a logged-in customer, and it routes on the server', async () => {
    sessionStorage.setItem('qs.token', 'test-token')
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/orders') return { body: [] }
      if (url.pathname === '/api/v1/ai/status')
        return { body: { configured: true, provider: 'x', model: 'y', assistants: [{ id: 'general', title: 'Ask QuickServe', description: '' }] } }
      if (url.pathname === '/api/v1/ai/chat')
        return {
          body: {
            conversation_id: 'c1',
            run_id: 'r1',
            answer: "It's being prepared.",
            outcome: 'answered',
            actions: [
              { tool: 'transfer_to_order_support', label: 'Passed to order help', status: 'ok' },
              { tool: 'diagnose_order', label: 'Checked kitchen and delivery progress', status: 'ok' },
            ],
            pending: [],
          },
        }
      return undefined
    })
    renderAt('/orders', [{ path: '/orders', element: <OrdersPage /> }])
    await userEvent.click(await screen.findByRole('button', { name: 'Ask QuickServe' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Where is my latest order?' }))
    expect(await screen.findByText("It's being prepared.")).toBeInTheDocument()
    expect(screen.getByText('Passed to order help: done')).toBeInTheDocument()
    // The delivery point goes along, so a food question asked here works too.
    expect(api.calls.find((c) => c.path === '/api/v1/ai/chat')!.body).toEqual({
      message: 'Where is my latest order?',
      assistant: 'general',
      place: { lat: 30.7333, lng: 76.7794, label: 'Sector 22, Chandigarh' },
    })
  })

  it('shows the dishes in each past order', async () => {
    sessionStorage.setItem('qs.token', 'test-token')
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/orders')
        return {
          body: [
            {
              id: 'o1',
              restaurant_id: 'r1',
              restaurant_name: 'Pal Dhaba',
              status: 'DELIVERED',
              grand_total: '420.00',
              item_count: 3,
              items: [
                { name: 'Butter Naan', quantity: 2 },
                { name: 'Dal Makhani', quantity: 1 },
              ],
              created_at: '2027-01-01T10:00:00Z',
            },
          ],
        }
      return undefined
    })
    renderAt('/orders', [{ path: '/orders', element: <OrdersPage /> }])
    expect(await screen.findByText('2 × Butter Naan, 1 × Dal Makhani')).toBeInTheDocument()
  })

  it("doesn't offer it to someone logged out", async () => {
    fakeApi(() => undefined)
    renderAt('/orders', [{ path: '/orders', element: <OrdersPage /> }])
    expect(screen.queryByRole('button', { name: 'Ask QuickServe' })).not.toBeInTheDocument()
  })
})
