import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { homeFor } from '../auth/RequireRole'
import { fakeApi, renderAt } from '../test/render'
import { AdminApp, PeoplePage } from './AdminApp'

const ADMIN = { id: 'a1', name: 'Asha Admin', email: 'admin@x.dev', role: 'ADMIN' }
const person = (over: object) => ({
  id: 'u1',
  name: 'Arushi Sharma',
  email: 'arushi@example.com',
  role: 'CUSTOMER',
  created_at: '2026-11-30T10:00:00Z',
  rider_online: null,
  ...over,
})

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

describe('admin People page', () => {
  it('is where an admin lands', () => {
    expect(homeFor('ADMIN')).toBe('/admin')
  })

  it('"Make rider" opens onboarding for that customer, and switching back asks first', async () => {
    let role = 'CUSTOMER'
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/users') return { body: [person({ role, rider_online: role === 'RIDER' ? false : null }), ADMIN_ROW] }
      if (url.pathname === '/api/v1/admin/riders/onboard' && request.method === 'POST') {
        role = 'RIDER'
        return { status: 201, body: { user_id: 'u1' } }
      }
      if (url.pathname === '/api/v1/admin/users/u1/role' && request.method === 'PATCH') {
        role = 'CUSTOMER'
        return { body: person({}) }
      }
      return undefined
    })
    renderAt('/admin/people', PEOPLE)
    const row = (await screen.findByText('Arushi Sharma')).closest('li')!
    await userEvent.click(within(row).getByRole('button', { name: 'Make rider' }))
    const dialog = screen.getByRole('dialog', { name: 'Onboard Arushi Sharma as a rider' })
    await userEvent.type(within(dialog).getByLabelText('Mobile number'), '98765 43210')
    await userEvent.type(within(dialog).getByLabelText('Registration number'), 'CH01AB1234')
    await userEvent.type(within(dialog).getByLabelText('Last 4 characters of the document number'), '4821')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Onboard rider' }))
    expect(api.calls.find((c) => c.method === 'POST')?.body).toEqual({
      user_id: 'u1',
      phone: '98765 43210',
      vehicle: 'BIKE',
      max_orders: 2,
      document_type: 'DRIVING_LICENCE',
      document_last4: '4821',
      vehicle_number: 'CH01AB1234',
    })
    expect(await within(row).findByText('Rider')).toBeInTheDocument()

    await userEvent.click(within(row).getByRole('button', { name: 'Make customer' }))
    expect(api.calls.some((c) => c.method === 'PATCH')).toBe(false) // nothing until confirmed
    await userEvent.click(within(row).getByRole('button', { name: 'Yes, make customer' }))
    expect(api.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ role: 'CUSTOMER' })
  })

  it('has no switch button for an owner or for the admin themself', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/users') return { body: [person({ id: 'o1', name: 'Owner Om', role: 'RESTAURANT_OWNER' }), ADMIN_ROW] }
      return undefined
    })
    renderAt('/admin/people', PEOPLE)
    await screen.findByText('Owner Om')
    expect(screen.queryByRole('button', { name: /^Make / })).not.toBeInTheDocument()
  })

  it('searches by text and role', async () => {
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/users') return { body: [] }
      return undefined
    })
    renderAt('/admin/people', PEOPLE)
    await userEvent.type(await screen.findByLabelText('Search by name or email'), 'arushi')
    await userEvent.click(screen.getByRole('button', { name: 'Riders' }))
    expect(await screen.findByText('No one matches that.')).toBeInTheDocument()
    await vi.waitFor(() => expect(api.calls.some((c) => c.path.includes('q=arushi') && c.path.includes('role=RIDER'))).toBe(true))
  })

  it('shows why a switch was refused', async () => {
    fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/users') return { body: [person({ role: 'RIDER', rider_online: false })] }
      if (request.method === 'PATCH') return { status: 409, body: { detail: "Arushi Sharma is carrying a delivery. Try again once it's delivered" } }
      return undefined
    })
    renderAt('/admin/people', PEOPLE)
    await userEvent.click(await screen.findByRole('button', { name: 'Make customer' }))
    await userEvent.click(screen.getByRole('button', { name: 'Yes, make customer' }))
    expect(await screen.findByText(/is carrying a delivery/)).toBeInTheDocument()
  })

  it('tells a non-admin this area is not for them', async () => {
    fakeApi((url) => (url.pathname === '/api/v1/users/me' ? { body: { ...ADMIN, role: 'CUSTOMER' } } : undefined))
    renderAt('/admin/people', PEOPLE)
    expect(await screen.findByText(/This screen is for QuickServe admins/)).toBeInTheDocument()
  })
})

const ADMIN_ROW = { ...ADMIN, created_at: '2026-11-01T00:00:00Z', rider_online: null }

const PEOPLE = [{ path: '/admin', element: <AdminApp />, children: [{ path: 'people', element: <PeoplePage /> }] }]
