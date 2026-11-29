import { act, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { focusManager } from '@tanstack/react-query'
import { useAuth } from '../auth/AuthProvider'
import { CUSTOMER, loginAsCustomer, serverCart } from '../test/cartFixtures'
import { fakeApi, renderAt } from '../test/render'
import { useCart } from './CartProvider'
import { itemCount } from './cart'

const guestCart = {
  restaurant: { id: 'r1', name: 'Pal Dhaba', region: 'north' },
  lines: [{ menuItemId: 'm1', name: 'Dal Makhani', price: '1.00', isVeg: true, qty: 2 }], // a tampered price, never sent
}
const restaurant = { id: 'r1', name: 'Pal Dhaba', region: 'north' as const }
const dal = { menuItemId: 'm1', name: 'Dal Makhani', price: '240.00', isVeg: true }

/** A tiny screen: the count, a + button, and a log-out button. */
function Probe() {
  const { cart, dispatch, mode } = useCart()
  const { logout } = useAuth()
  return (
    <div>
      <p>mode: {mode}</p>
      <p>count: {itemCount(cart)}</p>
      <button type="button" onClick={() => dispatch({ type: 'add', restaurant, item: dal })}>
        plus
      </button>
      <button type="button" onClick={() => void logout()}>
        log out
      </button>
    </div>
  )
}

const probe = () => renderAt('/', [{ path: '/', element: <Probe /> }])

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
})

describe('guest cart and login', () => {
  it('merges the guest cart into the saved cart, then forgets it in this browser', async () => {
    localStorage.setItem('qs.cart', JSON.stringify(guestCart))
    loginAsCustomer() // just logged in
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/cart') return { body: serverCart([{ menu_item_id: 'm2', name: 'Butter Naan', quantity: 1, unit_price: '40.00' }]) }
      if (url.pathname === '/api/v1/cart/merge')
        return {
          body: {
            cart: serverCart([
              { menu_item_id: 'm2', name: 'Butter Naan', quantity: 1, unit_price: '40.00' },
              { menu_item_id: 'm1', name: 'Dal Makhani', quantity: 2, unit_price: '240.00' },
            ], { version: 2 }),
            conflict: false,
            combined: [],
            capped: [],
            skipped: [],
            guest_restaurant: 'Pal Dhaba',
          },
        }
      return undefined
    })
    probe()
    expect(await screen.findByText('count: 3')).toBeInTheDocument()
    const merge = api.calls.find((c) => c.path === '/api/v1/cart/merge')
    // Ids and quantities only: the browser's price is never sent.
    expect(merge?.body).toEqual({ restaurant_id: 'r1', items: [{ menu_item_id: 'm1', quantity: 2 }], on_conflict: 'ask' })
    await vi.waitFor(() => expect(JSON.parse(localStorage.getItem('qs.cart')!).lines).toEqual([]))
  })

  it('asks which cart to keep when they come from two restaurants, and loses neither until then', async () => {
    localStorage.setItem('qs.cart', JSON.stringify(guestCart))
    loginAsCustomer()
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/cart') return { body: serverCart([{ menu_item_id: 'x1', name: 'Idli', quantity: 1, unit_price: '60.00' }]) }
      if (url.pathname === '/api/v1/cart/merge' && request.method === 'POST') {
        const choice = (api.calls.at(-1)!.body as { on_conflict: string }).on_conflict
        if (choice === 'ask')
          return { body: { cart: serverCart([{ menu_item_id: 'x1', name: 'Idli', quantity: 1, unit_price: '60.00' }]), conflict: true, saved_restaurant: 'Saravana Bhavan', guest_restaurant: 'Pal Dhaba' } }
        return { body: { cart: serverCart([{ menu_item_id: 'm1', name: 'Dal Makhani', quantity: 2, unit_price: '240.00' }], { version: 3 }), conflict: false, guest_restaurant: 'Pal Dhaba' } }
      }
      return undefined
    })
    probe()
    const useGuest = await screen.findByRole('button', { name: 'Use Pal Dhaba', hidden: true })
    expect(screen.getByText('Saravana Bhavan', { selector: 'strong' })).toBeInTheDocument()
    expect(JSON.parse(localStorage.getItem('qs.cart')!).lines).toHaveLength(1) // still kept
    await userEvent.click(useGuest)
    expect(await screen.findByText('count: 2')).toBeInTheDocument()
    expect(api.calls.filter((c) => c.path === '/api/v1/cart/merge').map((c) => (c.body as { on_conflict: string }).on_conflict)).toEqual(['ask', 'use_guest'])
    await vi.waitFor(() => expect(JSON.parse(localStorage.getItem('qs.cart')!).lines).toEqual([]))
  })

  it('keeps the guest cart if the merge fails, to try again later', async () => {
    localStorage.setItem('qs.cart', JSON.stringify(guestCart))
    loginAsCustomer()
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/cart') return { body: serverCart([]) }
      if (url.pathname === '/api/v1/cart/merge') return { status: 503, body: { detail: 'down' } }
      return undefined
    })
    probe()
    await vi.waitFor(() => expect(api.calls.some((c) => c.path === '/api/v1/cart/merge')).toBe(true))
    expect(JSON.parse(localStorage.getItem('qs.cart')!).lines).toHaveLength(1)
  })

  it('logging out leaves the saved cart alone and shows an empty cart on this device', async () => {
    loginAsCustomer()
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/cart') return { body: serverCart([{ menu_item_id: 'm1', name: 'Dal Makhani', quantity: 2, unit_price: '240.00' }]) }
      if (url.pathname === '/api/v1/auth/logout') return { body: {} }
      return undefined
    })
    probe()
    expect(await screen.findByText('count: 2')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'log out' }))
    expect(await screen.findByText('mode: guest')).toBeInTheDocument()
    expect(screen.getByText('count: 0')).toBeInTheDocument() // the next person here doesn't see it
    expect(api.calls.some((c) => c.method === 'DELETE' && c.path === '/api/v1/cart')).toBe(false)
  })
})

describe('server cart under fast taps', () => {
  it('sends taps one at a time, in order, and ends on the right count', async () => {
    loginAsCustomer()
    let qty = 1
    let inFlight = 0
    let maxInFlight = 0
    fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/cart') return { body: serverCart([{ menu_item_id: 'm1', name: 'Dal Makhani', quantity: qty, unit_price: '240.00' }], { version: qty }) }
      if (url.pathname === '/api/v1/cart/items' && request.method === 'POST') {
        qty += 1
        return { body: serverCart([{ menu_item_id: 'm1', name: 'Dal Makhani', quantity: qty, unit_price: '240.00' }], { version: qty }) }
      }
      return undefined
    })
    const realFetch = globalThis.fetch
    vi.stubGlobal('fetch', async (r: Request) => {
      inFlight += 1
      maxInFlight = Math.max(maxInFlight, inFlight)
      await new Promise((res) => setTimeout(res, 15)) // a slow network
      try {
        return await realFetch(r)
      } finally {
        inFlight -= 1
      }
    })
    probe()
    expect(await screen.findByText('count: 1')).toBeInTheDocument()
    const plus = screen.getByRole('button', { name: 'plus' })
    await userEvent.click(plus)
    await userEvent.click(plus)
    await userEvent.click(plus)
    expect(screen.getByText('count: 4')).toBeInTheDocument() // at once, before any answer
    await vi.waitFor(() => expect(qty).toBe(4))
    expect(await screen.findByText('count: 4')).toBeInTheDocument()
    expect(maxInFlight).toBe(1) // never two cart calls at the same time
  })

  it('ignores an answer older than the cart on screen', async () => {
    loginAsCustomer()
    let gets = 0
    fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/cart') {
        gets += 1
        // The first load is version 3. A later refresh returns version 3 again
        // (a lagging read), after the tap already produced version 5.
        return { body: serverCart([{ menu_item_id: 'm1', name: 'Dal Makhani', quantity: 1, unit_price: '240.00' }], { version: 3 }) }
      }
      if (url.pathname === '/api/v1/cart/items' && request.method === 'POST')
        return { body: serverCart([{ menu_item_id: 'm1', name: 'Dal Makhani', quantity: 2, unit_price: '240.00' }], { version: 5 }) }
      return undefined
    })
    probe()
    expect(await screen.findByText('count: 1')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'plus' }))
    expect(await screen.findByText('count: 2')).toBeInTheDocument()
    // Coming back to the tab refetches...
    act(() => {
      focusManager.setFocused(false)
      focusManager.setFocused(true)
    })
    await vi.waitFor(() => expect(gets).toBeGreaterThan(1))
    // ...but the stale answer doesn't undo the tap.
    expect(screen.getByText('count: 2')).toBeInTheDocument()
    focusManager.setFocused(undefined)
  })
})
