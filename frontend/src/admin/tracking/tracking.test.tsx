import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../../test/render'
import { AdminApp } from '../AdminApp'
import type { TrackedRider } from './api'
import { AlertsPage } from './AlertsPage'
import { LiveTrackingPage } from './LiveTrackingPage'

// Leaflet needs a real browser layout; the page is tested with a stand-in map
// that shows what it was given.
vi.mock('./TrackingMap', () => ({
  default: ({ riders, detail, onSelect }: { riders: TrackedRider[]; detail: { planned_route: unknown[] } | null; onSelect: (id: string) => void }) => (
    <div data-testid="map">
      {riders.map((r) => (
        <button key={r.user_id} type="button" onClick={() => onSelect(r.user_id)}>
          dot {r.name}
        </button>
      ))}
      {detail && <span>planned {detail.planned_route.length}</span>}
    </div>
  ),
}))

const ADMIN = { id: 'a1', name: 'Asha Admin', email: 'admin@x.dev', role: 'ADMIN' }
const NOW = new Date().toISOString()
const rider = (over: object = {}) => ({
  user_id: 'r1',
  name: 'Bilal Khan',
  rider_code: 'QSR-1001',
  is_demo_fleet: false,
  is_online: true,
  location: { lat: 30.7365, lng: 76.781 },
  location_source: 'GPS',
  accuracy_m: 12,
  last_update: NOW,
  seconds_since_update: 20,
  tracking_lost: false,
  trip: {
    batch_id: 'b1',
    restaurant: 'Sharma Dhaba',
    pickup: { lat: 30.7398, lng: 76.7827 },
    picked_up: true,
    deliver_by: NOW,
    eta_at: NOW,
    running_late: true,
    stops: [{ order_id: '12345678-aaaa-bbbb-cccc-000000000000', sequence: 1, drop: { lat: 30.7333, lng: 76.7794 }, status: 'OUT_FOR_DELIVERY', planned_at: NOW }],
  },
  open_alerts: 1,
  ...over,
})
const alert = (over: object = {}) => ({
  id: 'al1',
  rider_id: 'r1',
  rider_name: 'Bilal Khan',
  rider_code: 'QSR-1001',
  batch_id: 'b1',
  order_id: null,
  kind: 'LONG_STOP',
  status: 'OPEN',
  summary: 'Stopped for 12 min away from the restaurant and the customers',
  metric: '12.00',
  location: { lat: 30.7365, lng: 76.781 },
  still_happening: true,
  first_seen_at: NOW,
  last_seen_at: NOW,
  events: [{ from_status: null, to_status: 'OPEN', note: 'Noticed automatically: stopped', by: 'System', created_at: NOW }],
  ...over,
})
const PAGE = { items: [alert()], total: 1, page: 1, page_size: 20, open: 1 }
const ROUTES = [
  {
    path: '/admin',
    element: <AdminApp />,
    children: [
      { path: 'tracking', element: <LiveTrackingPage /> },
      { path: 'alerts', element: <AlertsPage /> },
    ],
  },
]

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

describe('live tracking and alerts', () => {
  it('shows riders on shift, and a chosen rider’s trip, freshness and alerts', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/rider-alerts') return { body: PAGE }
      if (url.pathname === '/api/v1/admin/tracking/riders')
        return { body: [rider(), rider({ user_id: 'r2', name: 'Fleet One', is_demo_fleet: true, location_source: 'SIMULATED', trip: null, open_alerts: 0 })] }
      if (url.pathname === '/api/v1/admin/tracking/riders/r1')
        return { body: { ...rider(), planned_route: [{ lat: 30.7398, lng: 76.7827 }, { lat: 30.7333, lng: 76.7794 }], actual_route: [], alerts: [alert()] } }
      return undefined
    })
    renderAt('/admin/tracking', ROUTES)
    expect(await screen.findByRole('heading', { name: 'Live tracking' })).toBeInTheDocument()
    expect(screen.getByText(/only while a rider is online or delivering/)).toBeInTheDocument()
    const nav = screen.getByRole('navigation', { name: 'Admin sections' })
    expect(within(nav).getByRole('link', { name: 'Live tracking' })).toHaveAttribute('href', '/admin/tracking')
    expect(await within(nav).findByLabelText('1 open')).toBeInTheDocument() // the Alerts badge

    expect(await screen.findByText('Running late', { selector: '.stat-label' })).toBeInTheDocument()
    expect(screen.getByText('Simulated')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Needs a look' }))
    expect(screen.queryByRole('button', { name: /Fleet One/, pressed: false })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'dot Bilal Khan' }))
    const panel = await screen.findByRole('region', { name: /Bilal Khan/ })
    expect(within(panel).getByText(/GPS · ±12 m/)).toBeInTheDocument()
    expect(within(panel).getByText(/no live traffic data/)).toBeInTheDocument()
    expect(within(panel).getByText(/Stopped for 12 min/)).toBeInTheDocument()
    expect(within(panel).getByRole('link', { name: 'Full profile' })).toHaveAttribute('href', '/admin/riders/r1')
    expect(await screen.findByText('planned 2')).toBeInTheDocument()
  })

  it('says so when nobody is on shift', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/rider-alerts') return { body: { ...PAGE, items: [], total: 0, open: 0 } }
      if (url.pathname === '/api/v1/admin/tracking/riders') return { body: [] }
      return undefined
    })
    renderAt('/admin/tracking', ROUTES)
    expect(await screen.findByText(/Nobody is on shift right now/)).toBeInTheDocument()
    expect(screen.queryByTestId('map')).not.toBeInTheDocument()
  })

  it('lists alerts with what else could explain them, and records a step with a note', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/rider-alerts') return { body: PAGE }
      if (url.pathname === '/api/v1/admin/rider-alerts/al1' && request.method === 'PATCH') return { body: alert({ status: 'RESOLVED' }) }
      return undefined
    })
    renderAt('/admin/alerts', ROUTES)
    expect(await screen.findByRole('heading', { name: 'Alerts' })).toBeInTheDocument()
    expect(screen.getByText(/never proof of wrongdoing/)).toBeInTheDocument()
    expect(await screen.findByText(/Traffic, a puncture, rain/)).toBeInTheDocument()
    expect(screen.getByText('Still happening')).toBeInTheDocument()
    expect(screen.getByText(/· System/)).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Mark resolved' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByRole('button', { name: 'Save' })).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('What was found and done'), 'Puncture, rider called in')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save' }))
    expect(api.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ status: 'RESOLVED', note: 'Puncture, rider called in' })

    await userEvent.click(screen.getByRole('button', { name: 'Location lost' }))
    expect(api.calls.some((c) => c.path.includes('kind=GPS_LOST'))).toBe(true)
  })
})
