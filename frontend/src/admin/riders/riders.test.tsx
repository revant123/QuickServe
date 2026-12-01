import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../../test/render'
import { AdminApp } from '../AdminApp'
import { RiderProfilePage } from './RiderProfilePage'
import { RidersPage } from './RidersPage'

const ADMIN = { id: 'a1', name: 'Asha Admin', email: 'admin@x.dev', role: 'ADMIN' }
const rider = (over: object = {}) => ({
  user_id: 'r1',
  rider_code: 'QSR-1001',
  name: 'Bilal Khan',
  email: 'bilal@example.com',
  phone: '+919812345670',
  avatar_url: null,
  rating_avg: null,
  rating_count: 0,
  total_deliveries: 12,
  completed_deliveries: 11,
  cancelled_deliveries: 1,
  availability: 'AVAILABLE',
  on_delivery: false,
  account_status: 'ACTIVE',
  verification_status: 'VERIFIED',
  vehicle: 'BIKE',
  is_demo_fleet: false,
  last_seen_at: '2026-12-01T05:00:00Z',
  joined_at: '2026-11-01T05:00:00Z',
  ...over,
})
const SUMMARY = { total: 3, available: 1, on_delivery: 1, offline: 0, pending: 1, suspended: 0, deactivated: 0, awaiting_verification: 1 }
const page = (items: object[], total = items.length, p = 1) => ({ items, total, page: p, page_size: 20 })
const detail = (over: object = {}) => ({
  ...rider(),
  max_orders: 2,
  is_online: true,
  verification: {
    status: 'VERIFIED',
    document_type: 'DRIVING_LICENCE',
    document_last4: '4821',
    vehicle_number: 'CH01AB1234',
    submitted_at: '2026-11-01T05:00:00Z',
    reviewed_at: '2026-11-01T06:00:00Z',
    reviewed_by: 'Asha Admin',
    rejection_reason: null,
  },
  status_history: [{ from_status: null, to_status: 'ACTIVE', reason: 'Documents verified', changed_by: 'Asha Admin', created_at: '2026-11-01T06:00:00Z' }],
  recent_deliveries: [],
  ...over,
})
const ROUTES = [
  {
    path: '/admin',
    element: <AdminApp />,
    children: [
      { path: 'riders', element: <RidersPage /> },
      { path: 'riders/:userId', element: <RiderProfilePage /> },
    ],
  },
]

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

describe('Rider Management', () => {
  it('shows the sidebar, statistics cards and the directory', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/riders/summary') return { body: SUMMARY }
      if (url.pathname === '/api/v1/admin/riders') return { body: page([rider(), rider({ user_id: 'r2', name: 'Fleet Rider', is_demo_fleet: true, availability: 'ON_DELIVERY' })]) }
      return undefined
    })
    renderAt('/admin/riders', ROUTES)
    expect(await screen.findByRole('heading', { name: 'Rider Management' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Rider Management' })).toHaveClass('active')
    expect(screen.getByRole('link', { name: 'People' })).toBeInTheDocument()
    const table = await screen.findByRole('table')
    const bilal = within(table).getByRole('link', { name: 'Bilal Khan' }).closest('tr')!
    expect(within(bilal).getByText('QSR-1001')).toBeInTheDocument()
    expect(within(bilal).getByText('+919812345670')).toBeInTheDocument()
    expect(within(bilal).getByText('Available')).toBeInTheDocument()
    expect(within(bilal).getByText('No ratings')).toBeInTheDocument()
    expect(within(table).getByText('Demo fleet')).toBeInTheDocument()
    const cards = screen.getByRole('group', { name: /Riders by status/ })
    expect(within(cards).getByRole('button', { name: /3\s*All riders/ })).toBeInTheDocument()
    expect(screen.getByText('1–2 of 2')).toBeInTheDocument()
  })

  it('searches, filters, sorts and pages through the server', async () => {
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/riders/summary') return { body: SUMMARY }
      if (url.pathname === '/api/v1/admin/riders') return { body: page([rider()], 45, Number(url.searchParams.get('page') ?? 1)) }
      return undefined
    })
    renderAt('/admin/riders', ROUTES)
    await screen.findByRole('table')
    const last = () => api.calls.filter((c) => c.path.startsWith('/api/v1/admin/riders?')).at(-1)!.path

    await userEvent.type(screen.getByLabelText('Search riders'), 'QSR-1001')
    await vi.waitFor(() => expect(last()).toContain('q=QSR-1001'))
    await userEvent.click(screen.getByRole('button', { name: /Pending verification/ }))
    await vi.waitFor(() => expect(last()).toContain('availability=PENDING'))
    await userEvent.click(screen.getByRole('button', { name: /^Completed/ }))
    await vi.waitFor(() => expect(last()).toMatch(/sort=completed_deliveries.*descending=true/))
    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    await vi.waitFor(() => expect(last()).toContain('page=2'))
    expect(await screen.findByText('Page 2 of 3')).toBeInTheDocument()
  })

  it('suspends a rider only after a reason is given', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/riders/summary') return { body: SUMMARY }
      if (url.pathname === '/api/v1/admin/riders') return { body: page([rider()]) }
      if (url.pathname === '/api/v1/admin/riders/r1/status' && request.method === 'POST') return { body: detail({ account_status: 'SUSPENDED' }) }
      return undefined
    })
    renderAt('/admin/riders', ROUTES)
    await userEvent.click(await screen.findByRole('button', { name: 'Suspend' }))
    const dialog = screen.getByRole('dialog', { name: 'Suspend Bilal Khan?' })
    expect(within(dialog).getByText(/Nothing is deleted/)).toBeInTheDocument()
    const yes = within(dialog).getByRole('button', { name: 'Yes, suspend' })
    expect(yes).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText(/Reason/), 'Three late deliveries')
    await userEvent.click(yes)
    expect(api.calls.find((c) => c.method === 'POST')?.body).toEqual({ action: 'SUSPEND', reason: 'Three late deliveries' })
    await vi.waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('shows a profile and approves pending documents', async () => {
    let verified = false
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/riders/r1' && !verified)
        return {
          body: detail({
            account_status: 'PENDING_VERIFICATION',
            availability: 'PENDING',
            verification_status: 'PENDING',
            verification: { ...detail().verification, status: 'PENDING', reviewed_at: null, reviewed_by: null },
          }),
        }
      if (url.pathname === '/api/v1/admin/riders/r1') return { body: detail() }
      if (url.pathname === '/api/v1/admin/riders/r1/verification' && request.method === 'POST') {
        verified = true
        return { body: detail() }
      }
      return undefined
    })
    renderAt('/admin/riders/r1', ROUTES)
    expect(await screen.findByRole('heading', { name: 'Bilal Khan' })).toBeInTheDocument()
    expect(screen.getByText('Driving licence ending 4821')).toBeInTheDocument()
    expect(screen.getByText('CH01AB1234')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Account status: Pending verification' })).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Approve documents' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Yes, approve' }))
    expect(api.calls.find((c) => c.method === 'POST')?.body).toEqual({ approve: true, reason: null })
    expect(await screen.findByRole('heading', { name: 'Account status: Active' })).toBeInTheDocument()
    expect(screen.getByText('Documents verified')).toBeInTheDocument() // the history
  })

  it('needs a reason to reject documents', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/riders/r1')
        return { body: detail({ verification_status: 'PENDING', verification: { ...detail().verification, status: 'PENDING' } }) }
      return undefined
    })
    renderAt('/admin/riders/r1', ROUTES)
    await userEvent.click(await screen.findByRole('button', { name: 'Reject' }))
    const dialog = screen.getByRole('dialog', { name: "Reject Bilal Khan's documents?" })
    expect(within(dialog).getByRole('button', { name: 'Yes, reject' })).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('What needs fixing'), 'Photo unreadable')
    expect(within(dialog).getByRole('button', { name: 'Yes, reject' })).toBeEnabled()
  })

  it('shows an empty directory helpfully', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/riders/summary') return { body: { ...SUMMARY, total: 0, available: 0, on_delivery: 0, pending: 0 } }
      if (url.pathname === '/api/v1/admin/riders') return { body: page([]) }
      return undefined
    })
    renderAt('/admin/riders', ROUTES)
    expect(await screen.findByText(/No riders yet\. Onboard one from a customer account\./)).toBeInTheDocument()
  })
})
