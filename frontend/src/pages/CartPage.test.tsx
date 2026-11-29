import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { CUSTOMER, loginAsCustomer, serverCart } from '../test/cartFixtures'
import { fakeApi, renderAt } from '../test/render'
import { CartPage } from './CartPage'

const guestCart = {
  restaurant: { id: 'r1', name: 'Pal Dhaba', region: 'north' },
  lines: [{ menuItemId: 'm1', name: 'Dal Makhani', price: '240.00', isVeg: true, qty: 2 }],
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
})

describe('Cart page', () => {
  it('a guest cart stays in this browser and asks to log in to check out', async () => {
    localStorage.setItem('qs.cart', JSON.stringify(guestCart))
    const api = fakeApi(() => ({ body: [] }))
    renderAt('/cart', [{ path: '/cart', element: <CartPage /> }])
    expect(screen.getByText('₹480', { selector: '.cart-subtotal' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Log in to check out' })).toHaveAttribute('href', '/login?next=/checkout')
    expect(screen.getByText(/Saved in this browser/)).toBeInTheDocument()
    expect(api.calls.some((c) => c.path.startsWith('/api/v1/cart'))).toBe(false) // a guest has no server cart
  })

  it('a customer sees the server cart, with sold-out and limited dishes kept and labelled', async () => {
    loginAsCustomer()
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/cart')
        return {
          body: serverCart([
            { menu_item_id: 'm1', name: 'Dal Makhani', quantity: 2, unit_price: '240.00' },
            { menu_item_id: 'm2', name: 'Paneer Tikka', quantity: 1, unit_price: '220.00', status: 'OUT_OF_STOCK', available: 0, message: 'Sold out. Remove it to order the rest of your cart.' },
            { menu_item_id: 'm3', name: 'Lassi', quantity: 5, unit_price: '80.00', status: 'LIMITED', available: 2, message: 'Only 2 left.' },
          ]),
        }
      return undefined
    })
    renderAt('/cart', [{ path: '/cart', element: <CartPage /> }])

    const paneer = (await screen.findByText('Paneer Tikka')).closest('li')!
    // The red label is there, and the line wasn't removed.
    expect(within(paneer).getByText('Out of stock')).toHaveClass('stock-label', 'out')
    expect(within(paneer).getByText(/Sold out/)).toBeInTheDocument()
    expect(within(paneer).getByRole('button', { name: 'Remove Paneer Tikka' })).toBeEnabled()
    const lassi = screen.getByText('Lassi').closest('li')!
    expect(within(lassi).getByText('Only 2 left')).toBeInTheDocument()
    expect(within(lassi).getByRole('button', { name: 'Change to 2' })).toBeInTheDocument()
    // Only what can be ordered is in the subtotal; checkout waits until it's fixed.
    expect(screen.getByText('₹480', { selector: '.cart-subtotal' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Fix the items marked above to check out' })).toBeDisabled()
    expect(screen.queryByRole('link', { name: /Proceed to checkout/ })).not.toBeInTheDocument()
  })

  it('shows a changed price, and the notice goes once the customer has seen it', async () => {
    loginAsCustomer()
    let acknowledged = false
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      const changed = { menu_item_id: 'm1', name: 'Dal Makhani', quantity: 1, unit_price: '260.00', price_when_added: '240.00', price_changed: !acknowledged }
      if (url.pathname === '/api/v1/cart') return { body: serverCart([changed]) }
      if (url.pathname === '/api/v1/cart/validate' && request.method === 'POST') {
        acknowledged = true
        return { body: serverCart([{ ...changed, price_changed: false, price_when_added: '260.00' }], { version: 2 }) }
      }
      return undefined
    })
    renderAt('/cart', [{ path: '/cart', element: <CartPage /> }])
    expect(await screen.findByText('Now ₹260 each (was ₹240)')).toBeInTheDocument()
    expect(screen.getByText('Price changed')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Got it' }))
    await vi.waitFor(() => expect(screen.queryByText('Price changed')).not.toBeInTheDocument())
    expect(api.calls.find((c) => c.path === '/api/v1/cart/validate')?.body).toEqual({ acknowledge_prices: true })
  })

  it('removing a dish is saved on the server', async () => {
    loginAsCustomer()
    let removed = false
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      const lines = [
        { menu_item_id: 'm1', name: 'Dal Makhani', quantity: 1, unit_price: '240.00' },
        { menu_item_id: 'm2', name: 'Butter Naan', quantity: 2, unit_price: '40.00' },
      ]
      if (url.pathname === '/api/v1/cart/items/line-2' && request.method === 'DELETE') {
        removed = true
        return { body: serverCart(lines.slice(0, 1), { version: 2 }) }
      }
      if (url.pathname === '/api/v1/cart') return { body: serverCart(removed ? lines.slice(0, 1) : lines) }
      return undefined
    })
    renderAt('/cart', [{ path: '/cart', element: <CartPage /> }])
    await userEvent.click(await screen.findByRole('button', { name: 'Remove Butter Naan' }))
    await vi.waitFor(() => expect(screen.queryByText('Butter Naan')).not.toBeInTheDocument())
    expect(api.calls.some((c) => c.method === 'DELETE' && c.path === '/api/v1/cart/items/line-2')).toBe(true)
    expect(screen.getByRole('link', { name: /Proceed to checkout/ })).toHaveAttribute('href', '/checkout')
  })
})
