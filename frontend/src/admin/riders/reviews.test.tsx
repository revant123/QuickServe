import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../../test/render'
import { AdminApp } from '../AdminApp'
import { RiderProfilePage } from './RiderProfilePage'
import { ReportsPage } from './reviews'

const ADMIN = { id: 'a1', name: 'Asha Admin', email: 'admin@x.dev', role: 'ADMIN' }
const review = (over: object = {}) => ({
  id: 'v1',
  order_id: '12345678-aaaa-bbbb-cccc-000000000000',
  rider_id: 'r1',
  rider_name: 'Bilal Khan',
  rider_code: 'QSR-1001',
  customer_id: 'c1',
  customer_name: 'Arushi Sharma',
  rating: 1,
  comment: 'Very late',
  problem_category: 'LATE',
  problem_details: 'Over an hour',
  report_status: 'OPEN',
  created_at: '2026-12-01T05:00:00Z',
  events: [{ from_status: null, to_status: 'OPEN', note: 'Reported by the customer: late', by: 'Customer', created_at: '2026-12-01T05:00:00Z' }],
  ...over,
})
const QUEUE = { items: [review()], total: 1, page: 1, page_size: 20, open: 1, investigating: 0 }
const ROUTES = [
  {
    path: '/admin',
    element: <AdminApp />,
    children: [
      { path: 'reports', element: <ReportsPage /> },
      { path: 'riders/:userId', element: <RiderProfilePage /> },
    ],
  },
]

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

describe('rider reports and ratings', () => {
  it('lists reports with a sidebar badge, and records an investigation step with a note', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/rider-reports') return { body: QUEUE }
      if (url.pathname === '/api/v1/admin/rider-reports/v1' && request.method === 'PATCH') return { body: review({ report_status: 'INVESTIGATING' }) }
      return undefined
    })
    renderAt('/admin/reports', ROUTES)
    expect(await screen.findByRole('heading', { name: 'Rider reports' })).toBeInTheDocument()
    const nav = screen.getByRole('navigation', { name: 'Admin sections' })
    expect(await within(nav).findByLabelText('1 open')).toBeInTheDocument()
    expect(await screen.findByText('“Very late”')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Bilal Khan' })).toHaveAttribute('href', '/admin/riders/r1')
    expect(screen.getByText('Report: Over an hour')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Mark investigating' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText(/a signal to look into, not proof/)).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('Note'), 'Called the rider')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(api.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ status: 'INVESTIGATING', note: 'Called the rider' })
  })

  it("shows a rider's rating summary, distribution and negative reviews on the profile", async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/rider-reports') return { body: { ...QUEUE, items: [], open: 0 } }
      if (url.pathname === '/api/v1/admin/riders/r1/reviews')
        return {
          body: {
            summary: { rating: '3.4', rating_count: 5, distribution: { 5: 2, 4: 1, 3: 0, 2: 1, 1: 1 }, complaints: 1, open_reports: 1 },
            recent_negative: [review()],
            items: [review(), review({ id: 'v2', rating: 5, comment: 'Lovely', problem_category: null, report_status: null, events: [] })],
            total: 2,
            page: 1,
            page_size: 10,
          },
        }
      if (url.pathname === '/api/v1/admin/riders/r1')
        return {
          body: {
            user_id: 'r1',
            rider_code: 'QSR-1001',
            name: 'Bilal Khan',
            email: 'b@x.dev',
            phone: null,
            avatar_url: null,
            rating_avg: '3.4',
            rating_count: 5,
            total_deliveries: 5,
            completed_deliveries: 5,
            cancelled_deliveries: 0,
            availability: 'OFFLINE',
            on_delivery: false,
            account_status: 'ACTIVE',
            verification_status: 'VERIFIED',
            vehicle: 'BIKE',
            is_demo_fleet: false,
            last_seen_at: null,
            joined_at: '2026-11-01T05:00:00Z',
            max_orders: 2,
            is_online: false,
            verification: { status: 'VERIFIED', document_type: null, document_last4: null, vehicle_number: null, submitted_at: null, reviewed_at: null, reviewed_by: null, rejection_reason: null },
            status_history: [],
            recent_deliveries: [],
          },
        }
      return undefined
    })
    renderAt('/admin/riders/r1', ROUTES)
    const section = (await screen.findByRole('heading', { name: 'Customer ratings and reviews' })).closest('section')!
    expect(await within(section).findByText('3.4★')).toBeInTheDocument()
    expect(within(section).getByText('5 ratings')).toBeInTheDocument()
    expect(within(section).getByText('1 complaint · 1 open')).toBeInTheDocument()
    expect(within(section).getByRole('list', { name: 'Ratings by stars' }).children).toHaveLength(5)
    expect(within(section).getByText('Recent negative reviews (last 30 days)')).toBeInTheDocument()
    expect(within(section).getByText(/never suspend anyone automatically/)).toBeInTheDocument()
    expect(within(section).getByText('“Lovely”')).toBeInTheDocument()
  })
})
