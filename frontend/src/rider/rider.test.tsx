import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { OrderPage } from '../pages/OrderPage'
import { fakeApi, renderAt } from '../test/render'
import { RiderHome } from './RiderApp'

const RIDER = { id: 'd1', name: 'Demo Rider', email: 'rider@x.dev', role: 'RIDER' }
const stop = (over: object) => ({
  id: 'o1',
  sequence: 1,
  deliver_by: new Date(Date.now() + 20 * 60_000).toISOString(),
  status: 'READY',
  restaurant_name: 'Marwar Rasoi',
  restaurant_address: 'Sector 21',
  restaurant_latitude: '30.727',
  restaurant_longitude: '76.793',
  delivery_address: 'House 12, Sector 22-B',
  delivery_latitude: '30.7333',
  delivery_longitude: '76.7794',
  distance_km: '2.0',
  item_count: 1,
  rider_pay: '32.00',
  assigned_at: new Date().toISOString(),
  created_at: new Date().toISOString(),
  ...over,
})
const day = (over: object = {}) => ({
  online: true,
  vehicle: 'BIKE',
  max_orders: 2,
  offer: null,
  active: [],
  delivered_today: [],
  deliveries_today: 0,
  earnings_today: '0',
  ...over,
})
const OFFER = {
  assignment_id: 'a1',
  expires_at: new Date(Date.now() + 40_000).toISOString(),
  restaurant_name: 'Marwar Rasoi',
  restaurant_address: 'Sector 21',
  order_count: 2,
  item_count: 3,
  total_distance_km: '3.1',
  rider_pay: '70',
  deliver_by: new Date(Date.now() + 25 * 60_000).toISOString(),
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

describe('Rider', () => {
  it('goes online from the offline screen', async () => {
    let online = false
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: RIDER }
      if (url.pathname === '/api/v1/rider/me') return { body: day({ online }) }
      if (url.pathname === '/api/v1/rider/status' && request.method === 'PUT') {
        online = true
        return { body: { user_id: 'd1', is_online: true, vehicle: 'BIKE', max_orders: 2, last_seen_at: null } }
      }
      return undefined
    })
    renderAt('/rider', [{ path: '/rider', element: <RiderHome /> }])
    await userEvent.click(await screen.findByRole('button', { name: 'Go online' }))
    expect(await screen.findByText("You're online")).toBeInTheDocument()
    // No GPS in the test browser: the server is told "online, location unknown".
    expect(api.calls.find((c) => c.method === 'PUT')?.body).toEqual({ online: true, location: null })
  })

  it('shows a two-order offer without addresses, with a countdown, and accepts it', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: RIDER }
      if (url.pathname === '/api/v1/rider/me') return { body: day({ offer: OFFER }) }
      if (url.pathname === '/api/v1/rider/offers/a1/accept' && request.method === 'POST')
        return { status: 409, body: { detail: 'This offer has expired' } }
      return undefined
    })
    renderAt('/rider', [{ path: '/rider', element: <RiderHome /> }])
    expect(await screen.findByText('New trip · 2 orders')).toBeInTheDocument()
    expect(screen.getByText(/You see the addresses after you accept/)).toBeInTheDocument()
    expect(screen.queryByText(/House 12/)).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /^Accept · 0:[34]\d$/ }))
    expect(await screen.findByText('This offer has expired')).toBeInTheDocument()
    expect(api.calls.some((c) => c.path === '/api/v1/rider/offers/a1/accept')).toBe(true)
  })

  it("can't pick up before the food is ready", async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: RIDER }
      if (url.pathname === '/api/v1/rider/me') return { body: day({ active: [stop({ status: 'PREPARING' })] }) }
      return undefined
    })
    renderAt('/rider', [{ path: '/rider', element: <RiderHome /> }])
    expect(await screen.findByRole('button', { name: "I've picked it up" })).toBeDisabled()
    expect(screen.getByRole('link', { name: 'Directions to the restaurant' })).toHaveAttribute(
      'href',
      'https://www.google.com/maps/dir/?api=1&destination=30.727%2C76.793',
    )
  })

  it('picks up both orders of a batch with one tap, then delivers them stop by stop', async () => {
    let pickedUp = false
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: RIDER }
      if (url.pathname === '/api/v1/rider/me') {
        const status = pickedUp ? 'OUT_FOR_DELIVERY' : 'READY'
        return { body: day({ active: [stop({ status }), stop({ id: 'o2', sequence: 2, status, delivery_address: 'House 40, Sector 22-C' })] }) }
      }
      if (url.pathname.endsWith('/status') && request.method === 'PATCH') {
        pickedUp = true
        return { body: {} }
      }
      return undefined
    })
    renderAt('/rider', [{ path: '/rider', element: <RiderHome /> }])
    expect(await screen.findByText('Both orders are packed and waiting.')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: "I've picked up both" }))
    expect(await screen.findByText('Stop 1 of 2: deliver to')).toBeInTheDocument()
    expect(screen.getByText('House 12, Sector 22-B')).toBeInTheDocument()
    const patches = api.calls.filter((c) => c.method === 'PATCH')
    expect(patches.map((c) => c.path)).toEqual(['/api/v1/orders/o1/status', '/api/v1/orders/o2/status'])
    expect(patches.every((c) => (c.body as { status: string }).status === 'OUT_FOR_DELIVERY')).toBe(true)
  })

  it('takes only digits for the delivery code and sends it with DELIVERED', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: RIDER }
      if (url.pathname === '/api/v1/rider/me') return { body: day({ active: [stop({ status: 'OUT_FOR_DELIVERY' })] }) }
      if (url.pathname === '/api/v1/orders/o1/status' && request.method === 'PATCH')
        return { status: 422, body: { detail: 'That code is wrong. 4 tries left.' } }
      return undefined
    })
    renderAt('/rider', [{ path: '/rider', element: <RiderHome /> }])
    const input = await screen.findByLabelText("Customer's 4-digit delivery code")
    await userEvent.type(input, '7a8-34')
    expect(input).toHaveValue('7834')
    await userEvent.click(screen.getByRole('button', { name: 'Mark delivered' }))
    expect(await screen.findByText('That code is wrong. 4 tries left.')).toBeInTheDocument()
    expect(api.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ status: 'DELIVERED', delivery_code: '7834' })
  })
})

describe('Customer order page', () => {
  it('shows the delivery code and who is delivering', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: { id: 'c1', name: 'Asha', email: 'a@x.dev', role: 'CUSTOMER' } }
      if (url.pathname === '/api/v1/orders/o1/timeline') return { body: [] }
      if (url.pathname === '/api/v1/orders/o1')
        return {
          body: {
            id: 'o1',
            customer_id: 'c1',
            restaurant_id: 'r1',
            status: 'PREPARING',
            delivery_address: 'House 12',
            item_total: '260.00',
            packaging_charge: '10.00',
            delivery_fee: '30.00',
            platform_fee: '10.00',
            small_order_fee: '0.00',
            surge_fee: '0.00',
            surge_reasons: null,
            discount: '0.00',
            coupon_code: null,
            gst_food: '13.50',
            gst_fees: '7.20',
            grand_total: '330.70',
            distance_km: '2.0',
            pay_by: new Date().toISOString(),
            paid_at: new Date().toISOString(),
            accept_by: null,
            cancel_reason: null,
            created_at: new Date().toISOString(),
            items: [],
            slot_start: null,
            slot_end: null,
            is_asap: true,
            rider_name: 'Demo Rider',
            delivery_code: '7834',
          },
        }
      return undefined
    })
    renderAt('/orders/o1', [{ path: '/orders/:id', element: <OrderPage /> }])
    expect(await screen.findByLabelText('Delivery code 7 8 3 4')).toHaveTextContent('7834')
    expect(screen.getByText(/Demo Rider is delivering your order/)).toBeInTheDocument()
  })
})
