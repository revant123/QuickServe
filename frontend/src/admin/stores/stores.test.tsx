import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../../test/render'
import { AdminApp } from '../AdminApp'
import { StoreAssignmentPage } from './StoreAssignmentPage'
import { StoreOwnerProfilePage } from './StoreOwnerProfilePage'
import { StoreOwnersPage } from './StoreOwnersPage'

const ADMIN = { id: 'a1', name: 'Asha Admin', email: 'admin@x.dev', role: 'ADMIN' }
const NOW = new Date().toISOString()
const row = (over: object = {}) => ({
  user_id: 'u1',
  owner_code: 'QSO-1001',
  name: 'Neha Rao',
  email: 'neha@shop.in',
  phone: '+919876543210',
  account_status: 'ACTIVE',
  stores: 2,
  primary_stores: 1,
  created_at: NOW,
  has_avatar: false,
  ...over,
})
const SUMMARY = { owners: 3, active: 2, suspended: 1, deactivated: 0, stores: 7, unassigned_stores: 1, stores_without_active_primary: 2 }
const store = (id: string, name: string, managers: object[] = []) => ({
  store_id: id,
  name,
  address: `${name}, Chandigarh`,
  is_open: true,
  managers,
  needs_attention: !managers.some((m) => (m as { is_primary: boolean }).is_primary),
})
const DETAIL = {
  ...row(),
  created_at: NOW,
  owner_since: NOW,
  must_change_password: false,
  stores: [
    { store_id: 's1', name: 'Pal Dhaba', address: 'Sector 28', is_open: true, is_primary: true, assigned_at: NOW, other_managers: 1 },
    { store_id: 's2', name: 'Sharma Sweets', address: 'Sector 9', is_open: true, is_primary: false, assigned_at: NOW, other_managers: 1 },
  ],
  status_history: [{ from_status: null, to_status: 'ACTIVE', reason: 'Account created by an admin', by: 'Asha Admin', created_at: NOW }],
  assignment_history: [
    { store_id: 's1', store_name: 'Pal Dhaba', manager_id: 'u1', manager_name: 'Neha Rao', action: 'PRIMARY_SET', note: '', by: 'Asha Admin', created_at: NOW },
  ],
}
const REPORT = {
  days: 30,
  since: NOW,
  until: NOW,
  stores: [
    {
      store_id: 's1', name: 'Pal Dhaba', is_primary: true, orders: 12, delivered: 10, cancelled_or_rejected: 2, missed: 1,
      food_sales: '4800.00', avg_order_value: '480.00', avg_prep_minutes: 14.5, completion_rate: 0.833, rating: '4.4', rating_count: 9,
    },
  ],
  totals: null,
} // prettier-ignore

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

const ROUTES = [
  {
    path: '/admin',
    element: <AdminApp />,
    children: [
      { path: 'store-owners', element: <StoreOwnersPage /> },
      { path: 'store-owners/assign', element: <StoreAssignmentPage /> },
      { path: 'store-owners/:userId', element: <StoreOwnerProfilePage /> },
    ],
  },
]

describe('Store Manager Management', () => {
  it('lists store owners with counts, and creates one with a one-time password shown once', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/store-owners/summary') return { body: SUMMARY }
      if (url.pathname === '/api/v1/admin/store-owners' && request.method === 'GET') return { body: { items: [row()], total: 1, page: 1, page_size: 20 } }
      if (url.pathname === '/api/v1/admin/store-owners' && request.method === 'POST')
        return { status: 201, body: { owner: { ...DETAIL, user_id: 'u9', name: 'Om Prakash', owner_code: 'QSO-1009' }, temporary_password: 'Xy7-one-time-pass' } }
      return { body: [] }
    })
    renderAt('/admin/store-owners', ROUTES)
    expect(await screen.findByRole('heading', { name: 'Store Manager Management' })).toBeInTheDocument()
    const nav = screen.getByRole('navigation', { name: 'Admin sections' })
    expect(within(nav).getByRole('link', { name: 'Store Manager Management' })).toHaveAttribute('href', '/admin/store-owners')
    expect(await screen.findByRole('link', { name: 'Neha Rao' })).toHaveAttribute('href', '/admin/store-owners/u1')
    expect(screen.getByText('QSO-1001')).toBeInTheDocument()
    expect(screen.getByText(/Stores needing a manager/)).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Add a store owner' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Full name'), 'Om Prakash')
    await userEvent.type(within(dialog).getByLabelText('Email'), 'om@shop.in')
    await userEvent.type(within(dialog).getByLabelText('Phone'), '98765 00000')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create store owner' }))
    expect(await within(dialog).findByLabelText('One-time password')).toHaveTextContent('Xy7-one-time-pass')
    expect(api.calls.find((c) => c.method === 'POST')?.body).toEqual({ name: 'Om Prakash', email: 'om@shop.in', phone: '98765 00000' })
  })

  it('assigns ticked stores to the chosen owner, optionally as primary', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/store-owners') return { body: { items: [row()], total: 1, page: 1, page_size: 8 } }
      if (url.pathname === '/api/v1/admin/stores')
        return {
          body: {
            items: [
              store('s1', 'Pal Dhaba'),
              store('s2', 'Sharma Sweets', [{ user_id: 'u2', name: 'Om Prakash', owner_code: 'QSO-1002', is_primary: true, account_status: 'ACTIVE' }]),
            ],
            total: 2,
            page: 1,
            page_size: 50,
          },
        }
      if (url.pathname === '/api/v1/admin/store-owners/u1/stores' && request.method === 'POST') return { body: DETAIL }
      return { body: [] }
    })
    renderAt('/admin/store-owners/assign', ROUTES)
    expect(await screen.findByRole('heading', { name: 'Store assignment' })).toBeInTheDocument()
    expect(await screen.findByText('No manager')).toBeInTheDocument()
    await userEvent.click(await screen.findByRole('button', { name: /Neha Rao/ }))
    await userEvent.click(screen.getByLabelText('Select Pal Dhaba'))
    await userEvent.click(screen.getByLabelText('Select Sharma Sweets'))
    await userEvent.click(screen.getByLabelText(/Make them the primary manager/))
    await userEvent.click(screen.getByRole('button', { name: 'Assign 2 stores to Neha Rao' }))
    expect(api.calls.find((c) => c.method === 'POST')?.body).toEqual({ store_ids: ['s1', 's2'], as_primary: true })
    expect(await screen.findByRole('link', { name: "Open Neha Rao's profile" })).toBeInTheDocument()
  })

  it('shows the profile, performance and history, and asks who takes over before removing a primary', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: ADMIN }
      if (url.pathname === '/api/v1/admin/store-owners/u1') return { body: DETAIL }
      if (url.pathname === '/api/v1/admin/store-owners/u1/performance') return { body: REPORT }
      if (url.pathname === '/api/v1/admin/stores')
        return {
          body: {
            items: [
              store('s1', 'Pal Dhaba', [
                { user_id: 'u1', name: 'Neha Rao', owner_code: 'QSO-1001', is_primary: true, account_status: 'ACTIVE' },
                { user_id: 'u2', name: 'Om Prakash', owner_code: 'QSO-1002', is_primary: false, account_status: 'ACTIVE' },
              ]),
            ],
            total: 1,
            page: 1,
            page_size: 50,
          },
        }
      if (url.pathname === '/api/v1/admin/store-owners/u1/stores/s1' && request.method === 'DELETE') return { body: DETAIL }
      return { body: [] }
    })
    renderAt('/admin/store-owners/u1', ROUTES)
    expect(await screen.findByRole('heading', { name: 'Neha Rao' })).toBeInTheDocument()
    expect(screen.getByText('+919876543210')).toBeInTheDocument()
    expect(screen.getByText('Primary')).toBeInTheDocument()
    expect(screen.getByText('Account created by an admin')).toBeInTheDocument()
    expect(await screen.findByText('₹4,800')).toBeInTheDocument()
    expect(screen.getByText('83%')).toBeInTheDocument()

    const pal = screen.getByText('Pal Dhaba', { selector: 'strong' }).closest('li')!
    await userEvent.click(within(pal).getByRole('button', { name: 'Remove' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByRole('button', { name: 'Remove' })).toBeDisabled()
    await userEvent.selectOptions(await within(dialog).findByRole('combobox'), 'u2')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Remove' }))
    expect(api.calls.some((c) => c.method === 'DELETE' && c.path.includes('new_primary_id=u2'))).toBe(true)
  })
})
