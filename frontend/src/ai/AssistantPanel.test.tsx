import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../test/render'
import { AssistantPanel } from './AssistantPanel'

const CUSTOMER = { id: 'c1', name: 'Arushi', email: 'a@x.dev', role: 'CUSTOMER' }
const STATUS = (configured: boolean) => ({
  configured,
  provider: configured ? 'generativelanguage.googleapis.com' : null,
  model: configured ? 'some-flash-model' : null,
  assistants: [
    { id: 'order_support', title: 'Order help', description: '' },
    { id: 'customer_ordering', title: 'Food assistant', description: '' },
  ],
})
const PLACE = { lat: 30.7333, lng: 76.7794, label: 'Sector 22, Chandigarh' }

function panel() {
  return (
    <AssistantPanel
      assistant="customer_ordering"
      title="Food assistant"
      buttonLabel="Ask the food assistant"
      intro="Ask for anything."
      starters={['Veg food for two under ₹250']}
      place={PLACE}
    />
  )
}

beforeEach(() => {
  // Like current Chrome: scrollIntoView exists and returns a Promise (jsdom has neither).
  Element.prototype.scrollIntoView = () => Promise.resolve() as unknown as void
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

describe('AssistantPanel', () => {
  it('says plainly when the assistant is not set up', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/ai/status') return { body: STATUS(false) }
      return undefined
    })
    renderAt('/', [{ path: '/', element: panel() }])
    await userEvent.click(await screen.findByRole('button', { name: 'Ask the food assistant' }))
    expect(await screen.findByText(/isn't set up yet/)).toBeInTheDocument()
    expect(screen.queryByPlaceholderText('Type a message')).not.toBeInTheDocument()
  })

  it('labels the offline demo, so nobody mistakes it for the real assistant', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/ai/status') return { body: { ...STATUS(true), provider: null, model: 'offline-demo', offline: true } }
      return undefined
    })
    renderAt('/', [{ path: '/', element: panel() }])
    await userEvent.click(await screen.findByRole('button', { name: 'Ask the food assistant' }))
    expect(await screen.findByRole('note')).toHaveTextContent(/Offline demo\. No AI model is connected/)
    expect(screen.getByPlaceholderText('Type a message')).toBeInTheDocument()
  })

  it('shows no offline label with a real model', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/ai/status') return { body: { ...STATUS(true), offline: false } }
      return undefined
    })
    renderAt('/', [{ path: '/', element: panel() }])
    await userEvent.click(await screen.findByRole('button', { name: 'Ask the food assistant' }))
    expect(await screen.findByPlaceholderText('Type a message')).toBeInTheDocument()
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
  })

  it('lists the suggested questions by topic, and a tap asks it', async () => {
    const withSuggestions = {
      ...STATUS(true),
      assistants: [
        {
          id: 'customer_ordering',
          title: 'Food assistant',
          description: '',
          suggestions: [
            { topic: 'Find food', questions: ['Veg food for two under ₹250', 'What can I get in under 30 minutes?', 'Any offers today?'] },
          ],
        },
      ],
    }
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/ai/status') return { body: withSuggestions }
      if (url.pathname === '/api/v1/ai/chat')
        return { body: { conversation_id: 'c', run_id: 'r', answer: 'Sharma Dhaba: 25-30 min.', outcome: 'answered', actions: [], pending: [] } }
      return undefined
    })
    renderAt('/', [{ path: '/', element: panel() }])
    await userEvent.click(await screen.findByRole('button', { name: 'Ask the food assistant' }))

    const list = await screen.findByRole('group', { name: 'Suggested questions' })
    const topic = within(list).getByRole('region', { name: 'Find food' })
    // The page's own starter isn't listed twice.
    expect(within(topic).queryByRole('button', { name: 'Veg food for two under ₹250' })).not.toBeInTheDocument()
    await userEvent.click(within(topic).getByRole('button', { name: 'What can I get in under 30 minutes?' }))

    expect(await screen.findByText('Sharma Dhaba: 25-30 min.')).toBeInTheDocument()
    expect(api.calls.find((c) => c.path === '/api/v1/ai/chat')!.body).toMatchObject({ message: 'What can I get in under 30 minutes?' })

    // After the first answer the list folds away, and comes back on request.
    expect(screen.queryByRole('group', { name: 'Suggested questions' })).not.toBeInTheDocument()
    const toggle = screen.getByRole('button', { name: 'Suggested questions' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(toggle)
    expect(screen.getByRole('button', { name: 'Hide suggested questions' })).toHaveAttribute('aria-expanded', 'true')
    expect(within(screen.getByRole('group', { name: 'Suggested questions' })).getByRole('button', { name: 'Any offers today?' })).toBeEnabled()
  })

  it('asks a guest to log in', async () => {
    sessionStorage.clear()
    fakeApi(() => undefined)
    renderAt('/', [{ path: '/', element: panel() }])
    await userEvent.click(screen.getByRole('button', { name: 'Ask the food assistant' }))
    expect(screen.getByRole('link', { name: 'Log in' })).toHaveAttribute('href', '/login')
  })

  it('shows what the assistant did, and adds to the cart only after the customer confirms', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/ai/status') return { body: STATUS(true) }
      if (url.pathname === '/api/v1/ai/chat')
        return {
          body: {
            conversation_id: 'conv1',
            run_id: 'r1',
            answer: 'Add 2 × Dal Tadka from Sharma Dhaba (₹110.00 each) to your cart?',
            outcome: 'needs_confirmation',
            actions: [{ tool: 'find_combos', label: 'Put together meal options', status: 'ok' }],
            pending: [
              { id: 'p1', action: 'add_to_cart', summary: 'Add 2 × Dal Tadka from Sharma Dhaba (₹110.00 each) to your cart?', expires_at: '2026-12-04T20:00:00Z' },
            ],
          },
        }
      if (url.pathname === '/api/v1/ai/confirmations/p1' && request.method === 'POST')
        return {
          body: {
            conversation_id: 'conv1',
            run_id: 'r2',
            answer: 'Added. Review your cart and check out when ready.',
            outcome: 'answered',
            actions: [{ tool: 'add_to_cart', label: 'Added to your cart', status: 'ok' }],
            pending: [],
          },
        }
      return undefined
    })
    renderAt('/', [{ path: '/', element: panel() }])
    await userEvent.click(await screen.findByRole('button', { name: 'Ask the food assistant' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Veg food for two under ₹250' }))

    const card = await screen.findByRole('group', { name: 'Needs your confirmation' })
    expect(within(card).getByText(/Add 2 × Dal Tadka/)).toBeInTheDocument()
    expect(screen.getByText('Put together meal options: done')).toBeInTheDocument()
    const chat = api.calls.find((c) => c.path === '/api/v1/ai/chat')!
    expect(chat.body).toEqual({ message: 'Veg food for two under ₹250', assistant: 'customer_ordering', place: PLACE })
    expect(api.calls.some((c) => c.path.startsWith('/api/v1/ai/confirmations'))).toBe(false)

    await userEvent.click(within(card).getByRole('button', { name: 'Yes, go ahead' }))
    expect(await screen.findByText('Added. Review your cart and check out when ready.')).toBeInTheDocument()
    expect(screen.getByText('Added to your cart: done')).toBeInTheDocument()
    const confirm = api.calls.find((c) => c.path === '/api/v1/ai/confirmations/p1')!
    expect(confirm.body).toEqual({ approve: true })
    expect(screen.queryByRole('group', { name: 'Needs your confirmation' })).not.toBeInTheDocument()
  })

  it('continues the same conversation and shows errors from the API', async () => {
    let n = 0
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/ai/status') return { body: STATUS(true) }
      if (url.pathname === '/api/v1/ai/chat') {
        n += 1
        if (n === 2) return { status: 429, body: { detail: "You've sent a lot of messages this hour. Try again a bit later." } }
        return { body: { conversation_id: 'conv1', run_id: `r${n}`, answer: 'Hello!', outcome: 'answered', actions: [], pending: [] } }
      }
      return undefined
    })
    renderAt('/', [{ path: '/', element: panel() }])
    await userEvent.click(await screen.findByRole('button', { name: 'Ask the food assistant' }))
    const input = await screen.findByPlaceholderText('Type a message')
    await userEvent.type(input, 'hi{Enter}')
    expect(await screen.findByText('Hello!')).toBeInTheDocument()
    await userEvent.type(input, 'again{Enter}')
    expect(await screen.findByRole('alert')).toHaveTextContent('a lot of messages')
    const second = api.calls.filter((c) => c.path === '/api/v1/ai/chat')[1]!
    expect((second.body as { conversation_id: string }).conversation_id).toBe('conv1')
  })
})
