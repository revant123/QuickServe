import { lazy, Suspense, useMemo, useState } from 'react'
import { Link } from 'react-router'
import { ErrorBox, Loading } from '../../components/ui'
import { ALERT_LABEL, SOURCE_LABEL, ago, clock, useLiveRiders, useRiderTrack, type TrackDetail, type TrackedRider } from './api'

const TrackingMap = lazy(() => import('./TrackingMap'))

const STALE_SECONDS = 120 // the app reports every 15-30 s: two minutes of silence is worth showing

type Filter = 'all' | 'trip' | 'attention'
const FILTERS: { key: Filter; label: string }[] = [
  { key: 'all', label: 'Everyone on shift' },
  { key: 'trip', label: 'On a delivery' },
  { key: 'attention', label: 'Needs a look' },
]

function needsLook(r: TrackedRider) {
  return r.tracking_lost || r.open_alerts > 0 || Boolean(r.trip?.running_late)
}

export function LiveTrackingPage() {
  const live = useLiveRiders()
  const [selected, setSelected] = useState<string | null>(null)
  const [filter, setFilter] = useState<Filter>('all')
  const track = useRiderTrack(selected)
  const riders = useMemo(() => live.data ?? [], [live.data])
  const shown = riders.filter((r) => (filter === 'trip' ? r.trip : filter === 'attention' ? needsLook(r) : true))

  return (
    <div className="stack">
      <div>
        <h1 className="page-title">Live tracking</h1>
        <p className="muted small">
          Riders on a shift or a delivery. Locations are collected only while a rider is online or delivering, at most every 10 seconds, and deleted after 30 days. Riders
          see that sharing is on in their app. Dots for the demo site's simulated riders are labelled “Simulated”.
        </p>
      </div>
      {live.isPending ? (
        <Loading label="Loading riders on shift" />
      ) : live.isError ? (
        <ErrorBox error={live.error} onRetry={() => live.refetch()} />
      ) : (
        <>
          <div className="stat-cards">
            <div className="stat-card static">
              <span className="stat-value">{riders.length}</span>
              <span className="stat-label">On shift</span>
            </div>
            <div className="stat-card static busy">
              <span className="stat-value">{riders.filter((r) => r.trip).length}</span>
              <span className="stat-label">On a delivery</span>
            </div>
            <div className="stat-card static warn">
              <span className="stat-value">{riders.filter((r) => r.trip?.running_late).length}</span>
              <span className="stat-label">Running late</span>
            </div>
            <div className="stat-card static">
              <span className="stat-value">{riders.filter((r) => r.tracking_lost).length}</span>
              <span className="stat-label">Location lost</span>
            </div>
          </div>
          {riders.length === 0 ? (
            <p className="notice">Nobody is on shift right now. Riders appear here when they go online.</p>
          ) : (
            <div className="tracking-layout">
              <div className="tracking-map-wrap">
                <Suspense fallback={<Loading label="Loading the map" />}>
                  <TrackingMap riders={riders} detail={track.data ?? null} selectedId={selected} onSelect={setSelected} />
                </Suspense>
                <p className="muted small map-legend">
                  <span className="dot trip" /> on a delivery <span className="dot idle" /> waiting <span className="dot alert" /> open alert <span className="dot lost" /> location
                  lost · faded dot: an area the rider chose, not GPS
                </p>
              </div>
              <div className="stack">
                <div className="chips" role="group" aria-label="Show">
                  {FILTERS.map((f) => (
                    <button key={f.key} type="button" className="chip" aria-pressed={filter === f.key} onClick={() => setFilter(f.key)}>
                      {f.label}
                    </button>
                  ))}
                </div>
                {shown.length === 0 ? (
                  <p className="notice">No riders match.</p>
                ) : (
                  <ul className="plain-list tracking-list">
                    {shown.map((r) => (
                      <li key={r.user_id}>
                        <button type="button" className={`tracking-row ${selected === r.user_id ? 'active' : ''}`} aria-pressed={selected === r.user_id} onClick={() => setSelected(r.user_id)}>
                          <span className="grow">
                            <strong>{r.name}</strong> <span className="mono muted">{r.rider_code}</span>
                            <br />
                            <span className="small muted">
                              {r.trip ? `${r.trip.restaurant} · ${r.trip.stops.length} drop${r.trip.stops.length === 1 ? '' : 's'}` : 'Waiting for orders'} · {ago(r.seconds_since_update)}
                            </span>
                          </span>
                          {r.is_demo_fleet && <span className="tag soft">Simulated</span>}
                          {r.tracking_lost && <span className="badge st-SUSPENDED">Lost</span>}
                          {r.trip?.running_late && <span className="badge rep-OPEN">Late</span>}
                          {r.open_alerts > 0 && <span className="nav-badge">{r.open_alerts}</span>}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )}
          {selected && (track.isPending ? <Loading label="Loading the rider" /> : track.isError ? <ErrorBox error={track.error} onRetry={() => track.refetch()} /> : <RiderPanel d={track.data} />)}
        </>
      )}
    </div>
  )
}

function RiderPanel({ d }: { d: TrackDetail }) {
  const stale = d.seconds_since_update != null && d.seconds_since_update > STALE_SECONDS
  const open = d.alerts.filter((a) => a.status === 'OPEN' || a.status === 'INVESTIGATING')
  return (
    <section className="panel" aria-labelledby="tracked-rider">
      <div className="panel-body stack">
        <div className="row between">
          <h2 id="tracked-rider" className="section-title">
            {d.name} <span className="mono muted small">{d.rider_code}</span>
          </h2>
          <Link to={`/admin/riders/${d.user_id}`} className="small">
            Full profile
          </Link>
        </div>
        <dl className="facts">
          <dt>Last update</dt>
          <dd>
            {clock(d.last_update)} ({ago(d.seconds_since_update)}){stale && <span className="badge rep-OPEN"> No update for a while</span>}
          </dd>
          <dt>Location</dt>
          <dd>
            {d.location ? `${d.location.lat.toFixed(5)}, ${d.location.lng.toFixed(5)}` : 'Unknown'} · {d.location_source ? SOURCE_LABEL[d.location_source] : 'Heartbeat'}
            {d.accuracy_m != null && ` · ±${d.accuracy_m} m`}
          </dd>
          <dt>Status</dt>
          <dd>{d.trip ? (d.trip.picked_up ? 'Delivering' : 'Riding to the restaurant') : d.is_online ? 'Online, waiting for orders' : 'Offline'}</dd>
        </dl>
        {d.tracking_lost && (
          <p className="notice warn">
            Nothing heard from this rider's app for over 5 minutes during a delivery. Usually a dead battery or no signal: try calling before assuming anything.
          </p>
        )}
        {d.trip && (
          <>
            <h3 className="strong">Current trip</h3>
            <dl className="facts">
              <dt>Pickup</dt>
              <dd>{d.trip.restaurant}</dd>
              <dt>Promised by</dt>
              <dd>{clock(d.trip.deliver_by)}</dd>
              <dt>Estimated arrival</dt>
              <dd>
                {d.trip.eta_at ? clock(d.trip.eta_at) : '—'} {d.trip.running_late && <span className="badge rep-OPEN">Running late</span>}
                <br />
                <span className="muted small">From the last location at average rider speed; no live traffic data, so treat it as approximate.</span>
              </dd>
            </dl>
            <ol className="small">
              {d.trip.stops.map((s) => (
                <li key={s.order_id}>
                  Order <span className="mono">#{s.order_id.slice(0, 8)}</span> · {s.status === 'DELIVERED' ? 'delivered' : s.status === 'OUT_FOR_DELIVERY' ? 'on the way' : 'at the restaurant'}
                  {s.planned_at && <span className="muted"> · planned {clock(s.planned_at)}</span>}
                </li>
              ))}
            </ol>
          </>
        )}
        <p className="muted small">
          Map: dashed = planned route (straight lines between stops), solid = the route actually taken ({d.actual_route.length} point{d.actual_route.length === 1 ? '' : 's'}
          {d.trip ? ' on this trip' : ' in the last hour'}).
        </p>
        {open.length > 0 && (
          <>
            <h3 className="strong">Open alerts</h3>
            <ul className="plain-list small">
              {open.map((a) => (
                <li key={a.id}>
                  <strong>{ALERT_LABEL[a.kind]}</strong>: {a.summary}
                </li>
              ))}
            </ul>
            <Link to="/admin/alerts" className="small">
              Investigate in Alerts
            </Link>
          </>
        )}
      </div>
    </section>
  )
}
