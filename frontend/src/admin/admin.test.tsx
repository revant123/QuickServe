import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { homeFor } from '../auth/RequireRole'
import { fakeApi, renderAt } from '../test/render'
import { AdminApp } from './AdminApp'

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

  it('makes a customer a rider after confirming', async () => {
    let role = 'CUSTOMER'
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/users') return { body: [person({ role, rider_online: role === 'RIDER' ? false : null }), ADMIN_ROW] }
      if (url.pathname === '/api/v1/admin/users/u1/role' && request.method === 'PATCH') {
        role = 'RIDER'
        return { body: person({ role: 'RIDER', rider_online: false }) }
      }
      return undefined
    })
    renderAt('/admin', [{ path: '/admin', element: <AdminApp /> }])
    const row = (await screen.findByText('Arushi Sharma')).closest('li')!
    expect(within(row).getByText('Customer')).toBeInTheDocument()

    await userEvent.click(within(row).getByRole('button', { name: 'Make rider' }))
    expect(within(row).getByText(/Make Arushi a delivery rider\?/)).toBeInTheDocument()
    expect(api.calls.some((c) => c.method === 'PATCH')).toBe(false) // nothing until confirmed
    await userEvent.click(within(row).getByRole('button', { name: 'Yes, make rider' }))

    expect(api.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ role: 'RIDER' })
    expect(await within(row).findByText('Rider')).toBeInTheDocument()
    expect(within(row).getByRole('button', { name: 'Make customer' })).toBeInTheDocument()
  })

  it('has no switch button for an owner or for the admin themself', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/users') return { body: [person({ id: 'o1', name: 'Owner Om', role: 'RESTAURANT_OWNER' }), ADMIN_ROW] }
      return undefined
    })
    renderAt('/admin', [{ path: '/admin', element: <AdminApp /> }])
    await screen.findByText('Owner Om')
    expect(screen.queryByRole('button', { name: /^Make / })).not.toBeInTheDocument()
  })

  it('searches by text and role', async () => {
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/users') return { body: [] }
      return undefined
    })
    renderAt('/admin', [{ path: '/admin', element: <AdminApp /> }])
    await userEvent.type(await screen.findByLabelText('Search by name or email'), 'arushi')
    await userEvent.click(screen.getByRole('button', { name: 'Riders' }))
    expect(await screen.findByText('No one matches that.')).toBeInTheDocument()
    await vi.waitFor(() => expect(api.calls.some((c) => c.path.includes('q=arushi') && c.path.includes('role=RIDER'))).toBe(true))
  })

  it('shows why a switch was refused', async () => {
    fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/users') return { body: [person({})] }
      if (request.method === 'PATCH') return { status: 409, body: { detail: "Arushi Sharma has an order in progress. Try again once it's delivered or cancelled" } }
      return undefined
    })
    renderAt('/admin', [{ path: '/admin', element: <AdminApp /> }])
    await userEvent.click(await screen.findByRole('button', { name: 'Make rider' }))
    await userEvent.click(screen.getByRole('button', { name: 'Yes, make rider' }))
    expect(await screen.findByText(/has an order in progress/)).toBeInTheDocument()
  })

  it('tells a non-admin this area is not for them', async () => {
    fakeApi((url) => (url.pathname === '/api/v1/users/me' ? { body: { ...ADMIN, role: 'CUSTOMER' } } : undefined))
    renderAt('/admin', [{ path: '/admin', element: <AdminApp /> }])
    expect(await screen.findByText(/This screen is for QuickServe admins/)).toBeInTheDocument()
  })
})

const ADMIN_ROW = { ...ADMIN, created_at: '2026-11-01T00:00:00Z', rider_online: null }
