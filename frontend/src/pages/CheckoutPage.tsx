import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { api, ApiError, unwrap, type Schemas } from '../api/client'
import { useCoupons } from '../api/queries'
import { useCart } from '../cart/CartProvider'
import { itemCount, estimatedItemTotal, orderable, type CartState } from '../cart/cart'
import { DishPicture } from '../components/DishPicture'
import { ErrorBox, Loading, TopBar } from '../components/ui'
import { DESKTOP, useMediaQuery } from '../lib/media'
import { useLocationPlace, type Place } from '../location/location'
import { rupees } from '../lib/money'
import { RegionStrip } from '../theme/Art'
import { LineBadges } from './CartPage'

const ADDRESS_KEY = 'qs.address'
// The server's wording (Phase 18). The same sentence whatever the reason: the
// customer is never told whether riders or the kitchen ran out.
export const SLOT_GONE = 'This delivery slot is currently unavailable. Please select another delivery slot.'

type Slot = Schemas['DeliverySlotOut']

function orderBody(cart: CartState, place: Place, address: string, coupon: string, slot: string | null): Schemas['OrderCreate'] {
  return {
    restaurant_id: cart.restaurant!.id,
    delivery_address: address.trim(),
    delivery_location: { lat: place.lat, lng: place.lng },
    // The quantities come from the server's cart; the prices never come from here at all.
    items: cart.lines.filter(orderable).map((l) => ({ menu_item_id: l.menuItemId, quantity: l.qty })),
    coupon_code: coupon.trim() || null,
    // null = as soon as possible
    delivery_slot_start: slot,
  }
}

/** The slot the customer means: a chosen start time, or the ASAP slot (null). */
function chosenSlot(slots: Slot[] | undefined, start: string | null): Slot | undefined {
  return start === null ? slots?.find((s) => s.asap) : slots?.find((s) => s.start === start)
}

/**
 * Delivery time: each window is just AVAILABLE or NOT AVAILABLE. No counts,
 * no reasons (the server doesn't send any). Unavailable windows are shown,
 * greyed out and disabled, so the customer sees the day's shape.
 */
export function SlotPicker({ slots, value, onChange }: { slots: Slot[]; value: string | null; onChange: (start: string | null) => void }) {
  return (
    <fieldset className="slot-picker">
      <legend className="section-title">Delivery time</legend>
      <div className="slot-grid">
        {slots.map((s) => {
          const key = s.asap ? 'asap' : s.start
          const checked = s.asap ? value === null : value === s.start
          return (
            <label key={key} className={`slot${s.available ? '' : ' unavailable'}${checked ? ' chosen' : ''}`}>
              <input
                type="radio"
                name="delivery-slot"
                value={key}
                checked={checked}
                disabled={!s.available}
                onChange={() => onChange(s.asap ? null : s.start)}
              />
              <span className="slot-time">{s.asap ? 'As soon as possible' : s.label}</span>
              {s.asap && <span className="slot-sub">by {s.label.split(' - ')[1]}</span>}
              <span className="slot-status">{s.available ? 'Available' : 'Not available'}</span>
            </label>
          )
        })}
      </div>
    </fieldset>
  )
}

/**
 * "Your order (3 items)": a small table, open beside the bill on a laptop,
 * folded into one line on a phone so the address and payment stay in reach.
 */
export function OrderSummary({ cart, onRemove }: { cart: CartState; onRemove: (menuItemId: string) => void }) {
  const wide = useMediaQuery(DESKTOP)
  const [open, setOpen] = useState(false)
  const shown = wide || open
  const count = itemCount(cart)
  const region = cart.restaurant!.region
  return (
    <section className="panel order-summary" aria-labelledby="summary-title">
      <div className="panel-body">
        <div className="row between nowrap">
          <h2 id="summary-title" className="section-title">
            Your order ({count} item{count === 1 ? '' : 's'})
          </h2>
          {!wide && (
            <button type="button" className="link-button" aria-expanded={open} aria-controls="summary-lines" onClick={() => setOpen((o) => !o)}>
              {open ? 'Hide' : `Show · ${rupees(estimatedItemTotal(cart))}`}
            </button>
          )}
        </div>
        {shown && (
          <table id="summary-lines" className="summary-table">
            <thead>
              <tr>
                <th scope="col">Dish</th>
                <th scope="col" className="num">
                  Qty
                </th>
                <th scope="col" className="num">
                  Price
                </th>
                <th scope="col">
                  <span className="visually-hidden">Remove</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {cart.lines.map((l) => (
                <tr key={l.menuItemId} className={orderable(l) ? '' : 'blocked'}>
                  <td>
                    <div className="summary-dish">
                      <DishPicture name={l.name} region={region} size={36} />
                      <div>
                        <span>{l.name}</span>
                        <span className="muted small">{rupees(l.price)} each</span>
                        <span className="line-badges">
                          <LineBadges line={l} />
                        </span>
                      </div>
                    </div>
                  </td>
                  <td className="num">{l.qty}</td>
                  <td className="num">{orderable(l) ? rupees(Number(l.price) * l.qty) : '—'}</td>
                  <td>
                    <button type="button" className="icon-button" aria-label={`Remove ${l.name}`} onClick={() => onRemove(l.menuItemId)}>
                      ×
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr>
                <th scope="row" colSpan={2}>
                  Subtotal
                </th>
                <td className="num">
                  <strong>{rupees(estimatedItemTotal(cart))}</strong>
                </td>
                <td />
              </tr>
            </tfoot>
          </table>
        )}
        <Link to="/cart" className="small">
          Edit cart
        </Link>
      </div>
    </section>
  )
}

/** Thrown before ordering when the fresh slot list says the chosen one has gone. */
class SlotGone extends Error {
  constructor() {
    super(SLOT_GONE)
  }
}

export function CheckoutPage() {
  const { cart, dispatch, loading, revalidate, error, mode } = useCart()
  const { place } = useLocationPlace()
  const [address, setAddress] = useState(() => localStorage.getItem(ADDRESS_KEY) ?? '')
  const [couponText, setCouponText] = useState('')
  const [coupon, setCoupon] = useState('')
  const [priceNotice, setPriceNotice] = useState<string | null>(null)
  const [slotStart, setSlotStart] = useState<string | null>(null) // null: as soon as possible
  const [slotNotice, setSlotNotice] = useState(false)
  const [checked, setChecked] = useState(false)
  const coupons = useCoupons(cart.restaurant?.id)
  const navigate = useNavigate()
  const queryClient = useQueryClient()

  // On the way in: check stock and prices again, now, on the server. Once we
  // know whose cart it is (after a refresh, the login is checked first).
  useEffect(() => {
    if (loading || checked || mode !== 'server') return
    void revalidate().finally(() => setChecked(true))
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per visit, when the cart is known
  }, [loading, mode])
  // A staff account (guest mode) has no server cart to check.
  const ready = checked || (!loading && mode !== 'server')

  useEffect(() => {
    try {
      localStorage.setItem(ADDRESS_KEY, address)
    } catch {
      /* fine */
    }
  }, [address])

  const canCheckout = cart.server?.canCheckout ?? false

  // Delivery windows for this restaurant and pin. Refreshed every 30 s while
  // the page is open, and once more right before the order is placed.
  const slots = useQuery({
    queryKey: ['slots', cart.restaurant?.id, place.lat, place.lng],
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET('/api/v1/restaurants/{restaurant_id}/delivery-slots', {
          params: {
            path: { restaurant_id: cart.restaurant!.id },
            query: { lat: place.lat, lng: place.lng },
          },
          signal,
        }),
      ),
    enabled: ready && !!cart.restaurant && cart.lines.length > 0,
    refetchInterval: 30_000,
    retry: false,
  })
  const slot = chosenSlot(slots.data, slotStart)
  const slotOk = slot?.available === true

  // The bill comes from the server: POST /orders/quote prices the cart right
  // now (fees, surge, GST, coupon), and reserves nothing.
  const quote = useQuery({
    queryKey: ['quote', cart.restaurant?.id, cart.lines.map((l) => [l.menuItemId, l.qty]), coupon, place.lat, place.lng, slotStart],
    queryFn: async () =>
      unwrap(
        await api.POST('/api/v1/orders/quote', {
          body: orderBody(cart, place, address || 'quote', coupon, slotStart),
        }),
      ),
    enabled: ready && canCheckout && cart.lines.length > 0,
    staleTime: 30_000,
    retry: false,
  })

  const placeOrder = useMutation({
    mutationFn: async () => {
      // Check the slot once more, right now: it may have filled up while the
      // customer was typing the address. (The order itself is checked again on
      // the server; this just saves a round trip in the common case.)
      const fresh = await slots.refetch()
      if (!chosenSlot(fresh.data, slotStart)?.available) throw new SlotGone()
      // A coupon the quote refused (say WELCOME50 on a second order) isn't in
      // the quoted total, so it isn't sent either: the order matches the bill shown.
      const usable = quote.data!.coupon_error ? '' : coupon
      const body = {
        ...orderBody(cart, place, address, usable, slotStart),
        expected_total: quote.data!.grand_total,
      }
      return unwrap(await api.POST('/api/v1/orders', { body }))
    },
    onSuccess: (order) => {
      // The server took the ordered dishes out of the saved cart, in the same
      // transaction as the order. Fetch it again rather than guessing.
      void queryClient.invalidateQueries({ queryKey: ['cart'] })
      queryClient.invalidateQueries({ queryKey: ['orders'] })
      queryClient.setQueryData(['order', order.id], order)
      navigate(`/orders/${order.id}`, { replace: true })
    },
    onError: (e) => {
      if (e instanceof SlotGone || (e instanceof ApiError && e.status === 409 && (e.body as { slot_unavailable?: boolean } | undefined)?.slot_unavailable)) {
        setSlotNotice(true)
        void queryClient.invalidateQueries({ queryKey: ['slots'] })
        return
      }
      if (!(e instanceof ApiError) || e.status !== 409) return
      const newTotal = (e.body as { new_grand_total?: string } | undefined)?.new_grand_total
      if (newTotal) {
        // PriceChanged: the bill moved between the quote and the tap (surge
        // started, a coupon ran out). Show the new total; never charge it silently.
        setPriceNotice(`The price changed to ${rupees(newTotal)}. Please check the new bill.`)
        queryClient.invalidateQueries({ queryKey: ['quote'] })
      } else {
        // OutOfStock: someone bought the last ones a moment ago. The order
        // check is the one that counts; show the cart as it is now.
        void revalidate()
      }
    },
  })

  if (!ready) return <Loading label="Checking stock and prices" />

  if (cart.lines.length === 0 || !cart.restaurant) {
    return (
      <div className="page">
        <TopBar title="Checkout" />
        <main className="stack center">
          <p className="empty">Your cart is empty.</p>
          <Link to="/" className="btn">
            Find something to eat
          </Link>
        </main>
      </div>
    )
  }

  const canOrder = canCheckout && quote.isSuccess && slotOk && address.trim().length >= 5 && !placeOrder.isPending
  const noSlots = slots.isSuccess && !slots.data.some((s) => s.available)
  // Shown when the chosen slot went while the page was open, or the order was refused for it.
  const showSlotGone = slotNotice || (slots.isSuccess && !!slot && !slot.available) || quote.data?.slot_available === false

  return (
    <div className="page cart checkout">
      <TopBar title="Checkout" />
      <main className="stack two-col">
        <div className="col-main">
          {!canCheckout && (
            <div className="notice" role="alert">
              <strong>Some dishes can't be ordered right now.</strong>
              <ul className="problems">
                {cart.server?.problems.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
              <Link to="/cart">Go back to the cart to fix them</Link>
            </div>
          )}
          {error !== null && <ErrorBox error={error} />}

          <section className="panel">
            <div className="panel-body">
              <label htmlFor="address" className="section-title">
                Delivery address
              </label>
              <p className="muted small">Delivering to the pin for {place.label}. Add the house number and landmark.</p>
              <textarea
                id="address"
                rows={2}
                value={address}
                onChange={(e) => setAddress(e.target.value)}
                placeholder="House 12, Sector 22-B, near the gurdwara"
                maxLength={500}
              />
            </div>
          </section>

          <section className="panel">
            <div className="panel-body">
              {slots.isPending && <Loading label="Finding delivery times" />}
              {slots.isError && <ErrorBox error={slots.error} onRetry={() => slots.refetch()} />}
              {slots.isSuccess && slots.data.length > 0 && (
                <SlotPicker
                  slots={slots.data}
                  value={slotStart}
                  onChange={(start) => {
                    setSlotStart(start)
                    setSlotNotice(false)
                  }}
                />
              )}
              {slots.isSuccess && (noSlots || slots.data.length === 0) ? (
                <p className="notice" role="alert">
                  No delivery times are available right now. Please try again in a little while.
                </p>
              ) : (
                showSlotGone && (
                  <p className="notice" role="alert">
                    {SLOT_GONE}
                  </p>
                )
              )}
            </div>
          </section>

          <section className="panel">
            <form
              className="panel-body"
              onSubmit={(e) => {
                e.preventDefault()
                setCoupon(couponText.trim().toUpperCase())
              }}
            >
              <label htmlFor="coupon" className="section-title">
                Coupon
              </label>
              <div className="row nowrap">
                <input
                  id="coupon"
                  value={couponText}
                  onChange={(e) => setCouponText(e.target.value)}
                  placeholder="WELCOME50"
                  maxLength={30}
                  autoCapitalize="characters"
                />
                <button type="submit" className="btn ghost">
                  Apply
                </button>
              </div>
              {coupons.data && coupons.data.length > 0 && (
                <div className="chips">
                  {coupons.data.map((c) => (
                    <button
                      key={c.code}
                      type="button"
                      className="chip"
                      aria-pressed={coupon === c.code}
                      onClick={() => {
                        setCouponText(c.code)
                        setCoupon(c.code)
                      }}
                      title={c.description}
                    >
                      {c.code}
                    </button>
                  ))}
                </div>
              )}
            </form>
          </section>
        </div>

        <div className="col-side">
          <OrderSummary cart={cart} onRemove={(menuItemId) => dispatch({ type: 'removeLine', menuItemId })} />

          <section className="panel bill" aria-labelledby="bill-title">
            <div className="panel-body">
              <h2 id="bill-title" className="section-title">
                Bill
              </h2>
              {!canCheckout && <p className="muted small">The bill appears once every dish can be ordered.</p>}
              {canCheckout && quote.isPending && <Loading label="Working out your bill" />}
              {quote.isError && <ErrorBox error={quote.error} onRetry={() => quote.refetch()} />}
              {quote.data && canCheckout && (
                <>
                  {quote.data.coupon_error && (
                    <div className="notice row between" role="alert">
                      <span>
                        <strong>{coupon}</strong> can't be used: {quote.data.coupon_error}
                      </span>
                      <button
                        type="button"
                        className="btn ghost"
                        onClick={() => {
                          setCoupon('')
                          setCouponText('')
                        }}
                      >
                        Remove
                      </button>
                    </div>
                  )}
                  <dl className="bill-lines">
                    {quote.data.lines.map((line) => (
                      <div key={line.key} className={Number(line.amount) < 0 ? 'discount' : ''}>
                        <dt>
                          {line.label}
                          {line.note && <span className="muted small"> · {line.note}</span>}
                        </dt>
                        <dd>{rupees(line.amount)}</dd>
                      </div>
                    ))}
                    <div className="total">
                      <dt>To pay</dt>
                      <dd>{rupees(quote.data.grand_total)}</dd>
                    </div>
                  </dl>
                </>
              )}
              {priceNotice && (
                <p className="notice" role="alert">
                  {priceNotice}
                </p>
              )}
              {placeOrder.isError && !showSlotGone && !(placeOrder.error instanceof ApiError && placeOrder.error.status === 409 && priceNotice) && (
                <ErrorBox error={placeOrder.error} />
              )}
            </div>
          </section>
        </div>
      </main>
      <div className="cart-bar">
        <RegionStrip region="plain" height={8} />
        <button
          type="button"
          onClick={() => {
            setPriceNotice(null)
            placeOrder.mutate()
          }}
          disabled={!canOrder}
        >
          <span>
            {!canCheckout
              ? 'Fix your cart to order'
              : address.trim().length < 5
                ? 'Add your address to order'
                : !slotOk
                  ? 'Choose a delivery time'
                  : placeOrder.isPending
                    ? 'Placing your order…'
                    : 'Place order'}
          </span>
          <span className="cart-bar-cta">{quote.data && canCheckout ? rupees(quote.data.grand_total) : ''}</span>
        </button>
      </div>
    </div>
  )
}
