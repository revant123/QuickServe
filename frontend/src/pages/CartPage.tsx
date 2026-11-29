import { Link } from 'react-router'
import { useAuth } from '../auth/AuthProvider'
import { useCart } from '../cart/CartProvider'
import { estimatedItemTotal, itemCount, MAX_QTY, orderable, type CartLine } from '../cart/cart'
import { ErrorBox, Loading, Stepper, TopBar, VegMark } from '../components/ui'
import { rupees } from '../lib/money'
import { RegionStrip } from '../theme/Art'
import { REGIONS } from '../theme/regions'

/** The red, gold and grey labels a line can carry (server cart only). */
export function LineBadges({ line }: { line: CartLine }) {
  return (
    <>
      {line.status === 'OUT_OF_STOCK' && <span className="stock-label out">Out of stock</span>}
      {line.status === 'UNAVAILABLE' && <span className="stock-label out">Unavailable</span>}
      {line.status === 'LIMITED' && <span className="stock-label limited">Only {line.available} left</span>}
      {line.priceChanged && (
        <span className="stock-label price" title={`Was ${rupees(line.priceWhenAdded ?? line.price)} when you added it`}>
          Price changed
        </span>
      )}
    </>
  )
}

export function CartPage() {
  const { cart, dispatch, mode, loading, error, clearError, acknowledgePrices, notice, dismissNotice } = useCart()
  const { loggedIn } = useAuth()

  if (loading) return <Loading label="Loading your cart" />

  if (cart.lines.length === 0 || !cart.restaurant) {
    return (
      <div className="page">
        <TopBar title="Cart" />
        <main className="stack center">
          {notice && <p className="notice">{notice}</p>}
          <p className="empty">Your cart is empty.</p>
          <Link to="/" className="btn">
            Find something to eat
          </Link>
        </main>
      </div>
    )
  }

  const accent = REGIONS[cart.restaurant.region].accent
  const count = itemCount(cart)
  const server = cart.server
  const blocked = server ? !server.canCheckout : false
  const anyPriceChanged = cart.lines.some((l) => l.priceChanged)

  return (
    <div className="page cart">
      <TopBar title="Cart" />
      <main className="stack two-col">
        <div className="col-main">
          {notice && (
            <div className="notice row between" role="status">
              <span>{notice}</span>
              <button type="button" className="btn ghost" onClick={dismissNotice}>
                OK
              </button>
            </div>
          )}
          {error !== null && <ErrorBox error={error} onRetry={clearError} />}
          <section className="panel">
            <RegionStrip region={cart.restaurant.region} height={10} />
            <div className="panel-body">
              <Link to={`/r/${cart.restaurant.id}`}>
                <h2 className="section-title">{cart.restaurant.name}</h2>
              </Link>
              {cart.restaurant.isOpen === false && (
                <p className="notice" role="alert">
                  {cart.restaurant.name} isn't taking orders right now. Your cart is saved for when it opens.
                </p>
              )}
              {anyPriceChanged && (
                <div className="notice row between" role="status">
                  <span>Some prices changed since you added these dishes. The new prices are shown.</span>
                  <button type="button" className="btn ghost" onClick={acknowledgePrices}>
                    Got it
                  </button>
                </div>
              )}
              <ul className="plain-list">
                {cart.lines.map((l) => (
                  <li key={l.menuItemId} className={`cart-line${orderable(l) ? '' : ' blocked'}`}>
                    <VegMark veg={l.isVeg} />
                    <div className="grow line-text">
                      <span>{l.name}</span>
                      <span className="line-badges">
                        <LineBadges line={l} />
                      </span>
                      {l.priceChanged && (
                        <span className="muted small">
                          Now {rupees(l.price)} each (was {rupees(l.priceWhenAdded ?? l.price)})
                        </span>
                      )}
                      {l.message && !l.priceChanged && <span className="muted small">{l.message}</span>}
                      {l.status === 'LIMITED' && l.available !== null && l.available !== undefined && l.available > 0 && (
                        <button type="button" className="link-button small" onClick={() => dispatch({ type: 'setQty', menuItemId: l.menuItemId, qty: l.available! })}>
                          Change to {l.available}
                        </button>
                      )}
                    </div>
                    <Stepper
                      qty={l.qty}
                      name={l.name}
                      accent={accent}
                      // More of a dish the server says can't be ordered is pointless; fewer always works.
                      disabled={l.qty >= MAX_QTY || !orderable(l)}
                      onAdd={() => dispatch({ type: 'add', restaurant: cart.restaurant!, item: l })}
                      onRemove={() => dispatch({ type: 'remove', menuItemId: l.menuItemId })}
                    />
                    <span className="amount">{orderable(l) ? rupees(Number(l.price) * l.qty) : '—'}</span>
                    <button type="button" className="icon-button" aria-label={`Remove ${l.name}`} onClick={() => dispatch({ type: 'removeLine', menuItemId: l.menuItemId })}>
                      ×
                    </button>
                  </li>
                ))}
              </ul>
              <button type="button" className="link-button small" onClick={() => dispatch({ type: 'clear' })}>
                Empty cart
              </button>
            </div>
          </section>
        </div>

        <div className="col-side">
          <section className="panel bill" aria-labelledby="cart-total-title">
            <div className="panel-body">
              <h2 id="cart-total-title" className="section-title">
                Subtotal ({count} item{count === 1 ? '' : 's'})
              </h2>
              <p className="cart-subtotal">{rupees(estimatedItemTotal(cart))}</p>
              {server && server.problems.length > 0 && (
                <ul className="problems" aria-label="Fix these to order">
                  {server.problems.map((p) => (
                    <li key={p}>{p}</li>
                  ))}
                </ul>
              )}
              <p className="muted small">
                {mode === 'server'
                  ? 'Saved to your account, on every device. Fees, taxes and coupons come at checkout.'
                  : 'Saved in this browser. Log in to keep it on every device; fees, taxes and coupons come at checkout.'}
              </p>
              {!loggedIn && (
                <Link to="/login?next=/checkout" className="btn">
                  Log in to check out
                </Link>
              )}
            </div>
          </section>
        </div>
      </main>
      {loggedIn && mode === 'server' && (
        <div className="cart-bar">
          <RegionStrip region="plain" height={8} />
          {blocked ? (
            <button type="button" disabled>
              <span>Fix the items marked above to check out</span>
            </button>
          ) : (
            <Link to="/checkout">
              <span>Proceed to checkout</span>
              <span className="cart-bar-cta">{rupees(estimatedItemTotal(cart))} ›</span>
            </Link>
          )}
        </div>
      )}
    </div>
  )
}
