import { Link } from 'react-router'
import { AssistantChat, AssistantPanel } from '../../ai/AssistantPanel'
import { useBatchingPreview, useRiderInsights, type BatchingPreview, type RiderOpsReport } from '../../ai/api'
import { ErrorBox, Loading } from '../../components/ui'
import { ALERT_LABEL } from '../tracking/api'

const STAGE: Record<RiderOpsReport['waiting_for_rider'][number]['stage'], string> = {
  not_batched: 'not batched yet',
  looking_for_rider: 'looking for a rider',
  offered: 'offered, waiting for an answer',
}

const minutes = (n: number) => `${n} min`

/**
 * The admin's operations assistant. Left: what needs attention, computed by
 * the server from the database (no AI, so it works even without a key).
 * Right: the Rider Operations assistant, which reads the same report and can
 * look into a rider. It can ask to take a trip back or suspend a rider, but
 * only when you ask, and only after you confirm the exact action it shows.
 */
export function AssistantPage() {
  return (
    <div className="stack">
      <div>
        <h1 className="page-title">Operations assistant</h1>
        <p className="muted small">
          What needs attention right now, and an assistant to look into it. Late trips and silent apps are signals, not proof: check before acting. The assistant never suspends a
          rider or moves a trip on its own; it asks you first, and every action is listed on the Requests page.
        </p>
        <div className="row">
          <AssistantPanel
            assistant="review_insights"
            title="Review insights"
            buttonLabel="Ask about reviews"
            buttonClass="btn ghost small-btn"
            intro="Ask which stores get the most complaints about something, or what customers report about riders."
            starters={['Which stores get the most complaints about cold food?', 'What do customers report about riders?']}
            footnote="AI can make mistakes. Counts and percentages come from QuickServe's labelled reviews."
          />
          <AssistantPanel
            assistant="batching"
            title="Batching"
            buttonLabel="Ask about batching"
            buttonClass="btn ghost small-btn"
            intro="Ask what's waiting to go out, why an order hasn't gone, or whether two orders can share a rider. The planner's rules decide; the assistant explains."
            starters={["What's waiting to go out?", 'Can the waiting orders go together?']}
            footnote="AI can make mistakes. Batches are checked against the real planner; making one or dispatching now asks you first."
          />
          <AssistantPanel
            assistant="store_manager"
            title="Store assistant"
            buttonLabel="Look into a store"
            buttonClass="btn ghost small-btn"
            intro="Ask about any store's kitchen speed, sold-out dishes or numbers. Changes ask you first."
            starters={['How is Sharma Dhaba doing this week?']}
            footnote="AI can make mistakes. Numbers come from QuickServe; any change asks you first."
          />
        </div>
      </div>
      <div className="ops-layout">
        <div className="stack-tight">
          <Attention />
          <Batching />
        </div>
        <section className="panel ops-chat" aria-labelledby="ops-chat-title">
          <div className="panel-body stack">
            <h2 id="ops-chat-title" className="section-title">
              Ask the assistant
            </h2>
            <AssistantChat
              assistant="general"
              intro="Ask about riders, batching, stores, reviews or a customer's order. Each question goes to the right specialist; answers come from QuickServe's live data."
              starters={['What needs attention right now?', "What's waiting to go out?", 'Which stores get the most complaints?']}
              footnote="AI can make mistakes. Numbers come from QuickServe; suspending a rider or moving a trip always asks you first."
            />
          </div>
        </section>
      </div>
    </div>
  )
}

function Attention() {
  const report = useRiderInsights()
  return (
    <section className="panel" aria-labelledby="attention-title">
      <div className="panel-body stack">
        <h2 id="attention-title" className="section-title">
          Needs attention
        </h2>
        {report.isPending ? (
          <Loading label="Checking riders and deliveries" />
        ) : report.isError ? (
          <ErrorBox error={report.error} onRetry={() => report.refetch()} />
        ) : (
          <Report r={report.data} />
        )}
      </div>
    </section>
  )
}

function Report({ r }: { r: RiderOpsReport }) {
  const kinds = Object.entries(r.open_alerts.by_kind)
  return (
    <>
      <p className="small">
        <strong>{r.riders_on_delivery}</strong> on a delivery · <strong>{r.riders_free}</strong> free to take one · <strong>{r.open_alerts.open}</strong> open alert
        {r.open_alerts.open === 1 ? '' : 's'}
        {r.open_alerts.open > 0 && (
          <>
            {' '}
            (<Link to="/admin/alerts">review</Link>)
          </>
        )}
      </p>
      {r.needs_attention === 0 && <p className="notice">Nothing needs attention right now.</p>}

      {r.app_not_reporting.length > 0 && (
        <div className="ops-group" role="group" aria-label="App not reporting">
          <h3 className="ops-h">App not reporting during a delivery</h3>
          <p className="muted tiny">Nothing heard for over {minutes(r.thresholds.app_not_reporting_after_minutes ?? 5)}. Often a battery or signal problem: call the rider.</p>
          <ul className="plain-list ops-list">
            {r.app_not_reporting.map((x) => (
              <li key={x.rider_id}>
                <Link to={`/admin/riders/${x.rider_id}`}>
                  {x.name} <span className="mono">{x.rider_code}</span>
                </Link>
                <span className="small">
                  {x.minutes_since_update === null ? 'never reported' : `silent ${minutes(x.minutes_since_update)}`} · {x.restaurant} ·{' '}
                  {x.picked_up ? `${x.stops_left} to deliver` : 'not picked up yet'}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {r.running_late.length > 0 && (
        <div className="ops-group" role="group" aria-label="Running late">
          <h3 className="ops-h">Running late</h3>
          <ul className="plain-list ops-list">
            {r.running_late.map((x) => (
              <li key={x.rider_id}>
                <Link to={`/admin/riders/${x.rider_id}`}>
                  {x.name} <span className="mono">{x.rider_code}</span>
                </Link>
                <span className="small">
                  {x.already_late ? `${minutes(x.late_by_minutes)} past the promise` : `expected ${minutes(x.late_by_minutes)} late`} · {x.restaurant} · {x.stops_left} to
                  deliver
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {r.waiting_for_rider.length > 0 && (
        <div className="ops-group" role="group" aria-label="Waiting for a rider">
          <h3 className="ops-h">Ready, waiting for a rider</h3>
          <p className="muted tiny">Ready for over {minutes(r.thresholds.waiting_for_rider_after_minutes ?? 5)} with no rider. Food is getting cold.</p>
          <ul className="plain-list ops-list">
            {r.waiting_for_rider.map((x) => (
              <li key={x.order_id}>
                <span>
                  {x.restaurant} <span className="mono">#{x.order_id.slice(0, 8)}</span>
                </span>
                <span className="small">
                  waiting {minutes(x.waiting_minutes)} · {STAGE[x.stage]}
                  {x.turned_down_by > 0 && ` · turned down by ${x.turned_down_by}`}
                </span>
              </li>
            ))}
          </ul>
          {r.waiting_for_rider_total > r.waiting_for_rider.length && <p className="muted small">and {r.waiting_for_rider_total - r.waiting_for_rider.length} more</p>}
        </div>
      )}

      {kinds.length > 0 && (
        <p className="muted small">
          Open alerts: {kinds.map(([k, n]) => `${ALERT_LABEL[k as keyof typeof ALERT_LABEL] ?? k} ${n}`).join(' · ')}
          {r.open_alerts.still_happening > 0 && ` (${r.open_alerts.still_happening} still happening)`}
        </p>
      )}
    </>
  )
}

function Batching() {
  const preview = useBatchingPreview()
  return (
    <section className="panel" aria-labelledby="batching-title">
      <div className="panel-body stack-tight">
        <h2 id="batching-title" className="section-title">
          Batching
        </h2>
        {preview.isPending ? (
          <Loading label="Checking what's waiting" />
        ) : preview.isError ? (
          <ErrorBox error={preview.error} onRetry={() => preview.refetch()} />
        ) : (
          <BatchingView p={preview.data} />
        )}
      </div>
    </section>
  )
}

const STAGE_WORD: Record<string, string> = { offered: 'offered, a rider is deciding', looking_for_rider: 'looking for a rider' }

function BatchingView({ p }: { p: BatchingPreview }) {
  const bags = Object.entries(p.free_by_bag)
  return (
    <>
      <p className="small">
        <strong>{p.waiting_orders.length}</strong> ready order{p.waiting_orders.length === 1 ? '' : 's'} not batched yet · <strong>{p.pending_batches.length}</strong> trip
        {p.pending_batches.length === 1 ? '' : 's'} waiting for a rider · <strong>{p.riders_free}</strong> rider{p.riders_free === 1 ? '' : 's'} free
        {bags.length > 0 && ` (bags: ${bags.map(([size, n]) => `${n}×${size}`).join(', ')})`}
      </p>
      {p.would_form.length > 0 && (
        <div className="ops-group" role="group" aria-label="Trips the planner would make">
          <h3 className="ops-h">Trips the planner would make now</h3>
          <ul className="plain-list ops-list">
            {p.would_form.map((b) => (
              <li key={b.refs.join()}>
                <span>
                  {b.restaurant} <span className="mono">{b.refs.join(' + ')}</span>
                </span>
                <span className="small">
                  {b.goes_now ? 'goes now' : 'not yet'}: {b.why} · {b.route_minutes} min route
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {p.pending_batches.length > 0 && (
        <div className="ops-group" role="group" aria-label="Trips waiting for a rider">
          <h3 className="ops-h">Waiting for a rider</h3>
          <ul className="plain-list ops-list">
            {p.pending_batches.map((b) => (
              <li key={b.batch_id}>
                <span>
                  {b.restaurant} · {b.orders} order{b.orders === 1 ? '' : 's'}
                </span>
                <span className="small">
                  {STAGE_WORD[b.stage] ?? b.stage} · {b.waiting_minutes} min
                  {b.turned_down_by > 0 && ` · turned down by ${b.turned_down_by}`}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {p.would_form.length === 0 && p.pending_batches.length === 0 && <p className="muted small">Nothing waiting to go out.</p>}
      <p className="muted tiny">
        Up to {p.settings.max_batch_orders_now} orders per trip right now (setting {p.settings.max_batch_orders}), doors within {p.settings.batch_radius_km} km, at most{' '}
        {p.settings.max_extra_minutes} min extra wait, routes up to {p.settings.max_route_minutes} min, batching window {p.settings.batching_window_seconds} s. Rider capacity is{' '}
        {p.settings.enforce_rider_capacity ? 'checked' : 'not checked'} when orders are placed.
      </p>
    </>
  )
}
