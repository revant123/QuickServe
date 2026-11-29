import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { CUSTOMER, loginAsCustomer, serverCart } from '../test/cartFixtures'
import { fakeApi, renderAt } from '../test/render'
import { CheckoutPage, SLOT_GONE } from './CheckoutPage'

const at = (h: number, m: number) => new Date(Date.UTC(2026, 10, 29, h, m)).toISOString().replace('.000Z', '+00:00')
const slot = (h: number, m: number, available: boolean, asap = false) => ({
  start: at(h, m),
  end: at(h, m + 30),
  label: asap ? '7:00 PM - 7:30 PM' : `slot ${h}:${m}`,
  available,
  asap,
})
const SLOTS = [slot(13, 30, true, true), slot(14, 0, false), slot(14, 30, true)]
const slotsRoute = (url: URL) => (url.pathname === '/api/v1/restaurants/r1/delivery-slots' ? { body: SLOTS } : undefined)

const dal = { menu_item_id: 'm1', name: 'Dal Makhani', quantity: 2, unit_price: '240.00' }
const quote = (total: string) => ({
  restaurant_id: 'r1',
  distance_km: '3.4',
  surge_reasons: [],
  coupon_code: null,
  coupon_error: null,
  item_total: '480.00',
  discount: '0.00',
  grand_total: total,
  slot_available: true,
  lines: [
    { key: 'items', label: 'Item total', amount: '480.00', note: null },
    { key: 'gst_food', label: 'GST on food (5%)', amount: '24.00', note: null },
  ],
})

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  localStorage.setItem('qs.address', 'House 12, Sector 22-B')
  loginAsCustomer()
})

function routes() {
  return [
    { path: '/checkout', element: <CheckoutPage /> },
    { path: '/orders/:id', element: <p>order page</p> },
  ]
}

describe('Checkout', () => {
  it('re-checks the cart on the way in and shows the compact order summary', async () => {
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/coupons') return { body: [] }
      if (slotsRoute(url)) return slotsRoute(url)
      if (url.pathname === '/api/v1/cart' || url.pathname === '/api/v1/cart/validate')
        return { body: serverCart([dal, { menu_item_id: 'm2', name: 'Butter Naan', quantity: 1, unit_price: '40.00' }]) }
      if (url.pathname === '/api/v1/orders/quote') return { body: quote('504.00') }
      return undefined
    })
    renderAt('/checkout', routes())
    const summary = await screen.findByRole('region', { name: 'Your order (3 items)' })
    expect(api.calls.some((c) => c.method === 'POST' && c.path === '/api/v1/cart/validate')).toBe(true)
    // On a phone it's folded into one line, so the address and payment stay close.
    const toggle = within(summary).getByRole('button', { name: 'Show · ₹520' })
    expect(within(summary).queryByRole('table')).not.toBeInTheDocument()
    await userEvent.click(toggle)
    const table = within(summary).getByRole('table')
    expect(within(table).getByRole('row', { name: /Dal Makhani.*2.*₹480/ })).toBeInTheDocument()
    expect(within(table).getByRole('row', { name: /Subtotal.*₹520/ })).toBeInTheDocument()
    expect(within(summary).getByRole('link', { name: 'Edit cart' })).toHaveAttribute('href', '/cart')
    expect(await screen.findByRole('button', { name: /Place order/ })).toBeEnabled()
  })

  it('a sold-out dish blocks the order, stays visible, and asks for no bill', async () => {
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/coupons') return { body: [] }
      if (slotsRoute(url)) return slotsRoute(url)
      if (url.pathname.startsWith('/api/v1/cart'))
        return { body: serverCart([dal, { menu_item_id: 'm2', name: 'Paneer Tikka', quantity: 1, unit_price: '220.00', status: 'OUT_OF_STOCK', available: 0, message: 'Sold out.' }]) }
      return undefined
    })
    renderAt('/checkout', routes())
    expect(await screen.findByText("Some dishes can't be ordered right now.")).toBeInTheDocument()
    expect(screen.getByText('Paneer Tikka: Sold out.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Fix your cart to order' })).toBeDisabled()
    expect(api.calls.some((c) => c.path.includes('/orders/quote'))).toBe(false)
  })

  it('never charges a changed price: a 409 shows the new total and refetches the bill', async () => {
    let quotes = 0
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/coupons') return { body: [] }
      if (slotsRoute(url)) return slotsRoute(url)
      if (url.pathname.startsWith('/api/v1/cart')) return { body: serverCart([dal]) }
      if (url.pathname === '/api/v1/orders/quote') return { body: quote(++quotes === 1 ? '504.00' : '514.00') }
      if (url.pathname === '/api/v1/orders' && request.method === 'POST')
        return { status: 409, body: { detail: 'The price changed', new_grand_total: '514.00' } }
      return undefined
    })
    renderAt('/checkout', routes())

    expect(await screen.findByText('GST on food (5%)')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Place order/ }))

    expect(await screen.findByText('The price changed to ₹514. Please check the new bill.')).toBeInTheDocument()
    const placed = api.calls.find((c) => c.method === 'POST' && c.path === '/api/v1/orders')
    // The order carried the total the customer saw and the SERVER cart's quantities.
    expect(placed?.body).toMatchObject({ expected_total: '504.00', delivery_address: 'House 12, Sector 22-B', items: [{ menu_item_id: 'm1', quantity: 2 }] })
    await vi.waitFor(() => expect(quotes).toBe(2))
    expect(api.fetchMock.mock.calls.every(([r]) => (r as Request).headers.get('Authorization') === 'Bearer test-token')).toBe(true)
  })

  it('does not send a coupon the quote refused, then opens the order', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/coupons') return { body: [] }
      if (slotsRoute(url)) return slotsRoute(url)
      if (url.pathname.startsWith('/api/v1/cart')) return { body: serverCart([dal]) }
      if (url.pathname === '/api/v1/orders/quote') return { body: { ...quote('504.00'), coupon_error: 'Only for your first order' } }
      if (url.pathname === '/api/v1/orders' && request.method === 'POST') return { status: 201, body: { id: 'o1' } }
      return undefined
    })
    renderAt('/checkout', routes())
    await userEvent.type(await screen.findByLabelText('Coupon'), 'welcome50')
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }))
    expect(await screen.findByText(/can't be used: Only for your first order/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Place order/ }))
    expect(await screen.findByText('order page')).toBeInTheDocument()
    const placed = api.calls.find((c) => c.method === 'POST' && c.path === '/api/v1/orders')
    expect(placed?.body).toMatchObject({ coupon_code: null, expected_total: '504.00' })
  })

  it('shows each delivery time as available or not, and sends the chosen one', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/coupons') return { body: [] }
      if (slotsRoute(url)) return slotsRoute(url)
      if (url.pathname.startsWith('/api/v1/cart')) return { body: serverCart([dal]) }
      if (url.pathname === '/api/v1/orders/quote') return { body: quote('504.00') }
      if (url.pathname === '/api/v1/orders' && request.method === 'POST') return { status: 201, body: { id: 'o1' } }
      return undefined
    })
    renderAt('/checkout', routes())
    const picker = await screen.findByRole('group', { name: 'Delivery time' })
    expect(within(picker).getByRole('radio', { name: /As soon as possible/ })).toBeChecked()
    expect(within(picker).getByRole('radio', { name: /slot 14:0.*Not available/ })).toBeDisabled()
    // Only the two words: no counts, no reasons, anywhere on the page.
    expect(picker.textContent).not.toMatch(/rider|kitchen|left|full|capacity/i)
    await userEvent.click(within(picker).getByRole('radio', { name: /slot 14:30.*Available/ }))
    await userEvent.click(await screen.findByRole('button', { name: /Place order/ }))
    expect(await screen.findByText('order page')).toBeInTheDocument()
    const placed = api.calls.find((c) => c.method === 'POST' && c.path === '/api/v1/orders')
    expect(placed?.body).toMatchObject({ delivery_slot_start: at(14, 30) })
    // The slot list was fetched again just before ordering.
    expect(api.calls.filter((c) => c.path.startsWith('/api/v1/restaurants/r1/delivery-slots')).length).toBeGreaterThan(1)
  })

  it('stops before ordering when the chosen slot has just gone', async () => {
    let lists = 0
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/coupons') return { body: [] }
      if (url.pathname === '/api/v1/restaurants/r1/delivery-slots')
        return { body: ++lists === 1 ? SLOTS : SLOTS.map((s) => (s.asap ? { ...s, available: false } : s)) }
      if (url.pathname.startsWith('/api/v1/cart')) return { body: serverCart([dal]) }
      if (url.pathname === '/api/v1/orders/quote') return { body: quote('504.00') }
      return undefined
    })
    renderAt('/checkout', routes())
    await userEvent.click(await screen.findByRole('button', { name: /Place order/ }))
    expect(await screen.findByText(SLOT_GONE)).toBeInTheDocument()
    expect(api.calls.some((c) => c.method === 'POST' && c.path === '/api/v1/orders')).toBe(false)
    expect(await screen.findByRole('button', { name: /Choose a delivery time/ })).toBeDisabled()
  })

  it('says the same simple thing when the server refuses the slot', async () => {
    fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/coupons') return { body: [] }
      if (slotsRoute(url)) return slotsRoute(url)
      if (url.pathname.startsWith('/api/v1/cart')) return { body: serverCart([dal]) }
      if (url.pathname === '/api/v1/orders/quote') return { body: quote('504.00') }
      if (url.pathname === '/api/v1/orders' && request.method === 'POST') return { status: 409, body: { detail: SLOT_GONE, slot_unavailable: true } }
      return undefined
    })
    renderAt('/checkout', routes())
    await userEvent.click(await screen.findByRole('button', { name: /Place order/ }))
    expect(await screen.findByText(SLOT_GONE)).toBeInTheDocument()
    expect(screen.getAllByText(SLOT_GONE)).toHaveLength(1) // not repeated as an error box
  })
})
