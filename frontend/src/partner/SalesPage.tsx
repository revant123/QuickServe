import { useState } from 'react'
import { useBestSellers, useSales, useStorePerformance } from '../api/partner'
import { AnimatedNumber, InteractiveCard } from '../components/motion'
import { ErrorBox, Loading, Ornament } from '../components/ui'
import { rupees } from '../lib/money'
import { todayLocal } from '../lib/time'
import { useCurrentRestaurant } from './PartnerApp'

export function SalesPage() {
  const restaurant = useCurrentRestaurant()
  const [day, setDay] = useState(todayLocal())
  const sales = useSales(restaurant.id, day)
  const best = useBestSellers(restaurant.id)

  return (
    <main className="stack sales">
      <div className="row between">
        <label htmlFor="sales-day" className="small">
          Day
        </label>
        <input id="sales-day" type="date" value={day} max={todayLocal()} onChange={(e) => setDay(e.target.value || todayLocal())} />
      </div>

      {sales.isPending ? (
        <Loading label="Adding up the day" />
      ) : sales.isError ? (
        <ErrorBox error={sales.error} onRetry={() => sales.refetch()} />
      ) : (
        <>
          <section className="panel payout" aria-labelledby="payout-title">
            <div className="panel-body">
              <p className="eyebrow">Estimated payout</p>
              <h2 id="payout-title" className="payout-amount">
                {rupees(sales.data.estimated_payout)}
              </h2>
              <dl className="bill-lines">
                <div>
                  <dt>Food sales (delivered, with packing)</dt>
                  <dd>{rupees(sales.data.food_sales)}</dd>
                </div>
                <div>
                  <dt>Your offers</dt>
                  <dd>− {rupees(sales.data.restaurant_discounts)}</dd>
                </div>
                <div>
                  <dt>Commission ({Number(sales.data.commission_percent)}%)</dt>
                  <dd>− {rupees(sales.data.commission)}</dd>
                </div>
                <div>
                  <dt>GST on commission</dt>
                  <dd>− {rupees(sales.data.gst_on_commission)}</dd>
                </div>
              </dl>
              <p className="muted small">
                Delivery and platform fees are the platform's, so they're not in your sales. Days are counted in {sales.data.timezone.replace('_', ' ')} time.
              </p>
            </div>
          </section>

          <div className="stat-grid">
            <Stat label="Delivered" value={sales.data.orders_delivered} />
            <Stat label="In progress" value={sales.data.orders_in_progress} />
            <Stat label="Cancelled or rejected" value={sales.data.orders_cancelled} />
            <Stat label="Missed (not accepted in time)" value={sales.data.orders_missed} warn={sales.data.orders_missed > 0} />
            <Stat label="Average prep time" value={sales.data.avg_prep_minutes == null ? '–' : `${sales.data.avg_prep_minutes} min`} />
          </div>

          {sales.data.top_items.length > 0 && (
            <section className="panel" aria-labelledby="top-title">
              <div className="panel-body">
                <h2 id="top-title" className="section-title">
                  Most ordered that day
                </h2>
                <ol className="ranked">
                  {sales.data.top_items.map((t) => (
                    <li key={t.name}>
                      {t.name} <span className="muted">× {t.quantity}</span>
                    </li>
                  ))}
                </ol>
              </div>
            </section>
          )}
        </>
      )}

      <Ornament>Best sellers, last 7 days</Ornament>
      {best.isPending ? (
        <Loading />
      ) : best.isError ? (
        <ErrorBox error={best.error} />
      ) : best.data.filter((b) => b.units_sold > 0).length === 0 ? (
        <p className="empty">No sales in the last 7 days yet.</p>
      ) : (
        <ol className="ranked panel panel-body" aria-label="Best sellers">
          {best.data.filter((b) => b.units_sold > 0).slice(0, 5).map((b) => (
            <li key={b.menu_item_id}>
              <strong>{b.name}</strong>
              <span className="muted small">
                {' '}
                {b.units_sold} sold · {b.units_per_hour.toFixed(1)} per hour on sale
                {b.sell_through != null ? ` · ${Math.round(b.sell_through * 100)}% sell-through` : ''}
                {b.sold_out_cycles > 0 ? ` · sold out ${b.sold_out_cycles}×` : ''}
              </span>
            </li>
          ))}
        </ol>
      )}
      <p className="footnote">Ranked by sales per hour while in stock, so a dish that sold out early isn't punished for it.</p>
      <Performance restaurantId={restaurant.id} />
    </main>
  )
}

const PERIODS = [7, 30, 90]

/** How the store did over a longer stretch than one day. */
function Performance({ restaurantId }: { restaurantId: string }) {
  const [days, setDays] = useState(30)
  const report = useStorePerformance(restaurantId, days)
  const s = report.data?.stores[0]
  return (
    <section className="stack" aria-labelledby="perf-title">
      <Ornament>
        <span id="perf-title">Store performance</span>
      </Ornament>
      <div className="row between">
        <div className="chips" role="group" aria-label="Period">
          {PERIODS.map((d) => (
            <button key={d} type="button" className="chip" aria-pressed={days === d} onClick={() => setDays(d)}>
              {d} days
            </button>
          ))}
        </div>
      </div>
      {report.isPending ? (
        <Loading label="Loading performance" />
      ) : report.isError ? (
        <ErrorBox error={report.error} onRetry={() => report.refetch()} />
      ) : !s || s.orders === 0 ? (
        <p className="empty">No paid orders in the last {days} days.</p>
      ) : (
        <>
          <div className="stats">
            <Stat label="Orders" value={s.orders} />
            <Stat label="Delivered" value={s.delivered} />
            <Stat label="Completion" value={s.completion_rate == null ? '—' : `${Math.round(s.completion_rate * 100)}%`} />
            <Stat label="Missed" value={s.missed} warn={s.missed > 0} />
            <Stat label="Food sales" value={Number(s.food_sales)} money />
            <Stat label="Avg order" value={s.avg_order_value == null ? '—' : Number(s.avg_order_value)} money />
            <Stat label="Prep time" value={s.avg_prep_minutes == null ? '—' : `${s.avg_prep_minutes} min`} />
            <Stat label="Rating" value={s.rating == null ? 'New' : `${s.rating}★`} />
          </div>
          <p className="footnote">Completion = delivered ÷ orders that finished (delivered, cancelled or rejected). Missed = rejected automatically because nobody accepted in time.</p>
        </>
      )}
    </section>
  )
}

/** A number rolls to its value (strings like "12 min" or "—" show as they are). */
function Stat({ label, value, warn = false, money = false }: { label: string; value: number | string; warn?: boolean; money?: boolean }) {
  return (
    <InteractiveCard>
      <div className={`stat ${warn ? 'warn' : ''}`}>
        <span className="stat-value">{typeof value === 'number' ? <AnimatedNumber value={value} rupees={money} /> : value}</span>
        <span className="stat-label">{label}</span>
      </div>
    </InteractiveCard>
  )
}
