import { useState } from 'react'
import { AssistantPanel } from '../ai/AssistantPanel'
import { useStoreInsights, type StoreInsights } from '../ai/api'
import { ErrorBox, Loading } from '../components/ui'
import { useCurrentRestaurant } from './PartnerApp'

const PERIODS = [7, 14, 30] as const
type Period = (typeof PERIODS)[number]

const hourLabel = (h: number) => `${h % 12 === 0 ? 12 : h % 12} ${h < 12 ? 'am' : 'pm'}`
const fmt = (n: number | null | undefined, unit = '') => (n === null || n === undefined ? '–' : `${n}${unit}`)

/**
 * The store's insights: how long the kitchen takes, what sells out, and what
 * reviews complain about. Every number is computed by the server from the
 * database (no AI), so this page works even when the assistant isn't set up.
 * The two assistants below read the same numbers and can explain them.
 */
export function InsightsPage() {
  const restaurant = useCurrentRestaurant()
  const [days, setDays] = useState<Period>(7)
  const insights = useStoreInsights(restaurant.id, days)

  return (
    <main className="stack insights">
      <div className="row between">
        <div className="chips" role="group" aria-label="Period">
          {PERIODS.map((d) => (
            <button key={d} type="button" className="chip" aria-pressed={days === d} onClick={() => setDays(d)}>
              Last {d} days
            </button>
          ))}
        </div>
      </div>
      <div className="row assistant-cta">
        <AssistantPanel
          assistant="store_manager"
          title="Store assistant"
          buttonLabel="Ask the store assistant"
          intro="Ask about kitchen speed, what sells out, or make a quick change. Changes always ask you first."
          starters={['How fast is my kitchen this week?', 'What keeps selling out?', 'How are we doing today?']}
          storeId={restaurant.id}
          footnote="AI can make mistakes. Numbers come from QuickServe; pausing orders or switching a dish off asks you first."
        />
        <AssistantPanel
          assistant="review_insights"
          title="Review insights"
          buttonLabel="Ask about reviews"
          buttonClass="btn ghost"
          intro="Ask what customers complain about, and whether it's getting better."
          starters={['What do customers complain about most?', 'Is cold food getting better?']}
          storeId={restaurant.id}
          footnote="AI can make mistakes. Counts and percentages come from QuickServe's labelled reviews."
        />
      </div>
      {insights.isPending ? (
        <Loading label="Working out your numbers" />
      ) : insights.isError ? (
        <ErrorBox error={insights.error} onRetry={() => insights.refetch()} />
      ) : (
        <>
          <Kitchen data={insights.data} />
          <SoldOut data={insights.data} />
          <Reviews data={insights.data} />
        </>
      )}
    </main>
  )
}

function Kitchen({ data }: { data: StoreInsights }) {
  const p = data.prep
  const slowest = Math.max(1, ...p.by_hour.map((h) => h.median_minutes))
  return (
    <section className="panel" aria-labelledby="kitchen-title">
      <div className="panel-body stack-tight">
        <h2 id="kitchen-title" className="section-title">
          Kitchen speed
        </h2>
        {p.orders_measured === 0 ? (
          <p className="muted small">No orders accepted and marked ready in this period yet.</p>
        ) : (
          <>
            <p className="small">
              Accept to ready, over <strong>{p.orders_measured}</strong> orders: median <strong>{fmt(p.median_minutes, ' min')}</strong>, slowest 10% over{' '}
              <strong>{fmt(p.p90_minutes, ' min')}</strong>. Customers are promised <strong>{p.promised_minutes} min</strong>;{' '}
              <strong>{p.over_promise}</strong> orders ({fmt(p.over_promise_percent, '%')}) took longer.
            </p>
            {p.by_hour.length > 0 && (
              <ul className="plain-list hour-bars" aria-label="Median preparation time by hour">
                {p.by_hour.map((h) => (
                  <li key={h.hour}>
                    <span className="hour">{hourLabel(h.hour)}</span>
                    <span className="bar" style={{ width: `${(h.median_minutes / slowest) * 100}%` }} aria-hidden="true" />
                    <span className="small">
                      {h.median_minutes} min · {h.orders} order{h.orders === 1 ? '' : 's'}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {p.slowest_dishes.length > 0 && (
              <p className="muted small">
                In the slowest orders: {p.slowest_dishes.map((d) => `${d.name} (${d.median_minutes} min, ${d.orders} orders)`).join(' · ')}. A hint where to look, not
                proof that dish is slow.
              </p>
            )}
          </>
        )}
      </div>
    </section>
  )
}

function SoldOut({ data }: { data: StoreInsights }) {
  const s = data.sold_out
  return (
    <section className="panel" aria-labelledby="soldout-title">
      <div className="panel-body stack-tight">
        <h2 id="soldout-title" className="section-title">
          Sold out
        </h2>
        {s.items.length === 0 ? (
          <p className="muted small">Nothing ran out of stock in this period.</p>
        ) : (
          <ul className="plain-list insight-list" aria-label="Dishes that sold out">
            {s.items.map((i) => (
              <li key={i.menu_item_id}>
                <strong>{i.name}</strong>
                {i.sold_out_now && <span className="tag soft">Out now</span>}
                <span className="small">
                  ran out {i.times_sold_out} time{i.times_sold_out === 1 ? '' : 's'} in {i.restocks} restock{i.restocks === 1 ? '' : 's'}
                  {i.median_minutes_to_sell_out !== null && `, usually ${i.median_minutes_to_sell_out} min after restocking`}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  )
}

function Reviews({ data }: { data: StoreInsights }) {
  const r = data.reviews
  return (
    <section className="panel" aria-labelledby="reviews-title">
      <div className="panel-body stack-tight">
        <h2 id="reviews-title" className="section-title">
          What reviews say
        </h2>
        <p className="small">
          <strong>{r.reviews}</strong> review{r.reviews === 1 ? '' : 's'}
          {r.average_rating !== null && <>, average {r.average_rating}★</>} · <strong>{r.with_comment}</strong> with a comment
          {r.waiting_for_label > 0 && ` (${r.waiting_for_label} still being read)`}
        </p>
        {r.categories.length === 0 ? (
          <p className="muted small">No comments about specific problems in this period.</p>
        ) : (
          <ul className="plain-list insight-list" aria-label="Review topics">
            {r.categories.map((c) => (
              <li key={c.category}>
                <span>
                  <strong>{c.label[0]!.toUpperCase() + c.label.slice(1)}</strong>{' '}
                  <span className="small">
                    {c.negative} complaint{c.negative === 1 ? '' : 's'}
                    {c.negative_percent !== null && ` (${c.negative_percent}% of reviewed comments)`}
                    {c.positive > 0 && ` · ${c.positive} positive`}
                    {c.negative_previous !== c.negative && ` · ${c.negative_previous} in the ${data.days} days before`}
                  </span>
                </span>
                {c.quotes.map((q, i) => (
                  <q key={i} className="small quote">
                    {q}
                  </q>
                ))}
              </li>
            ))}
          </ul>
        )}
        <p className="muted tiny">Each review is sorted into topics once (by the AI assistant when it's set up, otherwise by keywords); every number here is counted from those labels.</p>
      </div>
    </section>
  )
}
