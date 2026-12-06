import { useMemo } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router'
import { useMenu, useRestaurant, useReviews } from '../api/queries'
import type { RestaurantCard } from '../api/types'
import { DishPicture } from '../components/DishPicture'
import { ReplaceCartDialog } from '../components/ReplaceCartDialog'
import { DishSkeletons, InteractiveCard, SparkOnTap } from '../components/motion'
import { CartBar, ErrorBox, Loading, Ornament, RatingBadge, Stepper, VegMark } from '../components/ui'
import { MAX_QTY, qtyOf } from '../cart/cart'
import { useAddToCart } from '../cart/useAddToCart'
import { rupees } from '../lib/money'
import { Drawing, RegionWash } from '../theme/Art'
import { drawingFor, photoFor, SIGNATURE } from '../theme/dishes'
import { REGIONS, regionFor } from '../theme/regions'

const BADGE_TEXT: Record<string, string> = {
  SELLING_FAST: 'Selling fast',
  ONLY_N_LEFT: 'Only a few left',
  SOLD_OUT: 'Sold out',
}


const slug = (text: string) => String(text ?? '').toLowerCase().replace(/[^a-z0-9]+/g, '-')

export function RestaurantPage() {
  const { id = '' } = useParams()
  const card = (useLocation().state as { card?: RestaurantCard } | null)?.card
  const restaurant = useRestaurant(id)
  const menu = useMenu(id)
  const reviews = useReviews(id)
  const { cart, add, remove, pending, confirm, cancel } = useAddToCart()
  const navigate = useNavigate()

  // Sections in the order the API sends (the fixed category order), dishes by name within each.
  const dishes = menu.data
  const groups = useMemo(() => {
    const out = new Map<string, NonNullable<typeof dishes>>()
    // `|| 'Menu'`: a server from before categories (briefly, during a deploy) sends none.
    for (const d of Array.isArray(dishes) ? dishes : []) {
      const category = d.category || 'Menu'
      out.set(category, [...(out.get(category) ?? []), d])
    }
    return [...out.entries()]
  }, [dishes])

  if (restaurant.isPending) return <Loading label="Opening the menu" />
  if (restaurant.isError) return <ErrorBox error={restaurant.error} onRetry={() => restaurant.refetch()} />

  const r = restaurant.data
  const region = regionFor(r.cuisines)
  const info = REGIONS[region]
  const hero = SIGNATURE[region]
  const heroPhoto = photoFor(hero)

  return (
    <div className="page restaurant">
      <header className="menu-hero">
        <RegionWash region={region} strength={0.9} />
        <button type="button" className="icon-btn floating" aria-label="Back to restaurants" onClick={() => (history.length > 1 ? navigate(-1) : navigate('/'))}>
          <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
            <path d="M15 18l-6-6 6-6" />
          </svg>
        </button>
        <div className="hero-dish">{heroPhoto ? <img src={heroPhoto} alt="" /> : <Drawing id={drawingFor(hero)} size={160} />}</div>
        <div className="cartouche">
          <span className="eyebrow" style={{ color: info.accent }}>
            {cuisineLabel(region === 'plain' ? null : info.label, r.cuisines)}
          </span>
          <h1>{r.name}</h1>
          <svg className="cartouche-rule" aria-hidden="true" width="120" height="10" viewBox="0 0 120 10">
            <path d="M0 5h50M70 5h50" stroke="currentColor" strokeWidth="1" />
            <path d="M60 1l4 4-4 4-4-4z" fill="currentColor" />
          </svg>
        </div>
      </header>

      <div className="menu-meta">
        <p className="meta-line">
          <RatingBadge rating={r.rating} count={r.rating_count} />
          <span className="muted">
            {r.rating_count} review{r.rating_count === 1 ? '' : 's'}
          </span>
          {card && (
            <>
              · {card.eta_text} · {card.distance_km} km
            </>
          )}
        </p>
        <p className="muted">
          {r.address}
          {!r.is_open && ' · Closed right now'}
        </p>
      </div>

      <main className="menu-card">
        <Ornament accent={info.accent}>Menu</Ornament>
        {menu.isPending && <DishSkeletons label="Loading dishes" />}
        {menu.isError && <ErrorBox error={menu.error} onRetry={() => menu.refetch()} />}
        {menu.data?.length === 0 && <p className="empty">No dishes are available right now.</p>}
        {groups.length > 2 && (
          <nav className="chips menu-jump" aria-label="Menu sections">
            {groups.map(([category, items]) => (
              <a key={category} className="chip" href={`#cat-${slug(category)}`}>
                {category} <span className="muted small">{items.length}</span>
              </a>
            ))}
          </nav>
        )}
        {groups.map(([category, items]) => (
          <section key={category} aria-labelledby={`cat-${slug(category)}`} className="menu-section">
            <h3 id={`cat-${slug(category)}`} className="menu-section-title">
              {category}
            </h3>
            <ul className="dishes">
              {items.map((d) => {
                const qty = cart.restaurant?.id === r.id ? qtyOf(cart, d.id) : 0
                const badge = d.badge === 'ONLY_N_LEFT' && d.units_left ? `Only ${d.units_left} left` : d.badge ? BADGE_TEXT[d.badge] : null
                return (
                  <li key={d.id} className={`dish ${d.orderable ? '' : 'sold-out'}`}>
                    <InteractiveCard className="dish-spot">
                      <div className="dish-text">
                        <div className="dish-marks">
                          <VegMark veg={d.is_veg} />
                          {badge && <span className="tag soft">{badge}</span>}
                        </div>
                        <h4>{d.name}</h4>
                        <p className="price">{rupees(d.price)}</p>
                        {d.description && <p className="muted small">{d.description}</p>}
                      </div>
                      <div className="dish-pic">
                        <DishPicture name={d.name} region={region} size={112} />
                        {d.orderable && r.is_open ? (
                          <SparkOnTap className="spark-floating">
                            <Stepper
                              qty={qty}
                              name={d.name}
                              accent={info.accent}
                              disabled={qty >= MAX_QTY || (d.units_left !== null && d.units_left !== undefined && qty >= d.units_left)}
                              onAdd={() => add({ id: r.id, name: r.name, region }, { menuItemId: d.id, name: d.name, price: d.price, isVeg: d.is_veg })}
                              onRemove={() => remove(d.id)}
                            />
                          </SparkOnTap>
                        ) : (
                          <span className="stepper floating disabled">{r.is_open ? 'Sold out' : 'Closed'}</span>
                        )}
                      </div>
                    </InteractiveCard>
                  </li>
                )
              })}
            </ul>
          </section>
        ))}

        {reviews.data && reviews.data.rating_count > 0 && (
          <section aria-labelledby="reviews-title" className="reviews">
            <Ornament accent={info.accent}>
              <span id="reviews-title">What people say</span>
            </Ornament>
            <ul className="plain-list">
              {reviews.data.reviews.map((rv) => (
                <li key={rv.id} className="review">
                  <span className="stars" aria-label={`${rv.rating} out of 5`}>
                    {'★'.repeat(rv.rating)}
                    <span aria-hidden="true" className="dim">
                      {'★'.repeat(5 - rv.rating)}
                    </span>
                  </span>
                  <strong>{rv.reviewer}</strong>
                  {rv.comment && <p>{rv.comment}</p>}
                </li>
              ))}
            </ul>
          </section>
        )}
      </main>
      <CartBar />
      <ReplaceCartDialog
        open={pending !== null}
        current={cart.restaurant?.name ?? ''}
        next={pending?.restaurant.name ?? ''}
        onConfirm={confirm}
        onCancel={cancel}
      />
    </div>
  )
}

/** "RAJASTHANI • STREET FOOD": the region, then the restaurant's own cuisines (shown in capitals by CSS). */
export function cuisineLabel(regionLabel: string | null, cuisines: string[]): string {
  const parts = regionLabel ? [regionLabel, ...cuisines.filter((c) => c.toLowerCase() !== regionLabel.toLowerCase())] : cuisines
  return parts.slice(0, 2).join(' • ') || 'Restaurant'
}
