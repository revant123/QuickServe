import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../test/render'
import { InsightsPage } from './InsightsPage'
import { PartnerTestProvider } from './PartnerApp'

const OWNER = { id: 'o1', name: 'Demo Owner', email: 'owner@x.dev', role: 'STORE_OWNER' }
const RESTAURANT = {
  id: 'r1',
  name: 'Marwar Rasoi',
  address: 'Sector 21',
  is_open: true,
  packaging_charge: '10.00',
  latitude: '30.727',
  longitude: '76.793',
  delivery_radius_km: '6.0',
  cuisines: ['Rajasthani'],
  avg_prep_minutes: 20,
  rating: null,
  rating_count: 0,
}
const insights = (days: number) => ({
  store_id: 'r1',
  store: 'Marwar Rasoi',
  days,
  since: '2026-11-28T00:00:00Z',
  until: '2026-12-05T00:00:00Z',
  prep: {
    orders_measured: 3,
    promised_minutes: 20,
    median_minutes: 20.0,
    p90_minutes: 28.0,
    over_promise: 1,
    over_promise_percent: 33.3,
    by_hour: [
      { hour: 13, orders: 2, median_minutes: 15.0 },
      { hour: 20, orders: 1, median_minutes: 30.0 },
    ],
    slowest_dishes: [{ name: 'Dal Baati', orders: 3, median_minutes: 20.0 }],
  },
  sold_out: {
    sold_out_now: 1,
    items: [
      {
        menu_item_id: 'm1',
        name: 'Ker Sangri',
        times_sold_out: 3,
        restocks: 3,
        median_minutes_to_sell_out: 240,
        sold_out_now: true,
        last_sold_out_at: '2026-12-04T10:00:00Z',
      },
    ],
  },
  reviews: {
    days,
    reviews: 5,
    average_rating: 2.8,
    with_comment: 4,
    labelled_with_comment: 4,
    waiting_for_label: 0,
    sentiment: { POSITIVE: 1, NEUTRAL: 0, NEGATIVE: 3 },
    categories: [
      {
        category: 'TEMPERATURE',
        label: 'food arriving cold',
        mentions: 2,
        negative: 2,
        positive: 0,
        negative_percent: 50.0,
        negative_previous: 1,
        quotes: ['Totally cold, also late'],
      },
    ],
  },
})

beforeEach(() => {
  Element.prototype.scrollIntoView = () => Promise.resolve() as unknown as void
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

function page() {
  return (
    <PartnerTestProvider restaurant={RESTAURANT as never}>
      <InsightsPage />
    </PartnerTestProvider>
  )
}

describe('partner Insights page', () => {
  it('shows kitchen speed, sold-out dishes and review complaints from the server', async () => {
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: OWNER }
      if (url.pathname === '/api/v1/ai/insights/store/r1') return { body: insights(Number(url.searchParams.get('days'))) }
      return undefined
    })
    renderAt('/partner/insights', [{ path: '/partner/insights', element: page() }])

    expect(await screen.findByText(/took longer/)).toHaveTextContent(
      'Accept to ready, over 3 orders: median 20 min, slowest 10% over 28 min. Customers are promised 20 min; 1 orders (33.3%) took longer.',
    )
    const hours = screen.getByRole('list', { name: 'Median preparation time by hour' })
    expect(within(hours).getByText('1 pm')).toBeInTheDocument()
    expect(within(hours).getByText('30 min · 1 order')).toBeInTheDocument()
    const sold = screen.getByRole('list', { name: 'Dishes that sold out' })
    expect(within(sold).getByText('Out now')).toBeInTheDocument()
    expect(within(sold).getByText(/ran out 3 times in 3 restocks, usually 240 min after restocking/)).toBeInTheDocument()
    const topics = screen.getByRole('list', { name: 'Review topics' })
    expect(within(topics).getByText(/2 complaints \(50% of reviewed comments\) · 1 in the 7 days before/)).toBeInTheDocument()
    expect(within(topics).getByText('Totally cold, also late')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Last 30 days' }))
    expect(await screen.findByText(/in the 30 days before/)).toBeInTheDocument()
    expect(api.calls.some((c) => c.path === '/api/v1/ai/insights/store/r1?days=30')).toBe(true)
  })

  it('passes the selected store to the assistant', async () => {
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: OWNER }
      if (url.pathname === '/api/v1/ai/insights/store/r1') return { body: insights(7) }
      if (url.pathname === '/api/v1/ai/status')
        return {
          body: {
            configured: true,
            provider: 'x',
            model: 'y',
            assistants: [
              { id: 'general', title: 'Ask QuickServe', description: '' },
              { id: 'store_manager', title: 'Store assistant', description: '' },
              { id: 'review_insights', title: 'Review insights', description: '' },
            ],
          },
        }
      if (url.pathname === '/api/v1/ai/chat')
        return { body: { conversation_id: 'c1', run_id: 'r1', answer: 'Median 20 min.', outcome: 'answered', actions: [], pending: [] } }
      return undefined
    })
    renderAt('/partner/insights', [{ path: '/partner/insights', element: page() }])
    await userEvent.click(await screen.findByRole('button', { name: 'Ask the assistant' }))
    await userEvent.click(await screen.findByRole('button', { name: 'How fast is my kitchen this week?' }))
    expect(await screen.findByText('Median 20 min.')).toBeInTheDocument()
    expect(api.calls.find((c) => c.path === '/api/v1/ai/chat')!.body).toEqual({
      message: 'How fast is my kitchen this week?',
      assistant: 'general',
      store_id: 'r1',
    })
  })
})
