import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { api, unwrap, type Schemas } from '../api/client'
import { useNearby } from '../api/partner'
import { ErrorBox, Loading } from '../components/ui'
import { PRESETS } from '../location/location'
import { rupees } from '../lib/money'
import { clock } from '../lib/time'

type Board = Schemas['NearbyBoard']
type Trip = Schemas['NearbyBatch']
type Waiting = Schemas['NearbyWaiting']

/** Where the rider said they are. `gps`: follow the phone; otherwise a fixed spot they picked. */
export interface Spot {
  lat: number
  lng: number
  label: string
  gps: boolean
}

const KEY = 'qs.rider.spot'

export function loadSpot(): Spot | null {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) ?? 'null') as Spot | null
    if (s && Number.isFinite(s.lat) && Number.isFinite(s.lng) && s.label) return s
  } catch {
    /* nothing saved */
  }
  return null
}

function saveSpot(s: Spot) {
  try {
    localStorage.setItem(KEY, JSON.stringify(s))
  } catch {
    /* used for this visit only */
  }
}

// 4 decimals is about 11 m: enough to measure the ride to a restaurant.
const round = (x: number) => Math.round(x * 1e4) / 1e4

/** The phone's position, rounded, with its own accuracy estimate in metres,
 * or an error message for the rider. */
export function gpsFix(): Promise<{ lat: number; lng: number; accuracy: number | null }> {
  return new Promise((resolve, reject) => {
    if (typeof navigator === 'undefined' || !navigator.geolocation) return reject(new Error('This phone or browser cannot share a location.'))
    navigator.geolocation.getCurrentPosition(
      (p) =>
        resolve({
          lat: round(p.coords.latitude),
          lng: round(p.coords.longitude),
          accuracy: Number.isFinite(p.coords.accuracy) ? Math.round(p.coords.accuracy) : null,
        }),
      (err) => reject(new Error(err.code === err.PERMISSION_DENIED ? 'Location permission was denied. Pick your area below instead.' : 'Could not get your location.')),
      { enableHighAccuracy: true, timeout: 10_000, maximumAge: 20_000 },
    )
  })
}

/** Step 1: "Where are you right now?" Picking an answer saves it and calls `onPick`. */
export function SpotChooser({ current, onPick, busy }: { current: Spot | null; onPick: (s: Spot) => void; busy: boolean }) {
  const [error, setError] = useState<string | null>(null)
  const [locating, setLocating] = useState(false)

  async function useGps() {
    setLocating(true)
    setError(null)
    try {
      const at = await gpsFix()
      pick({ lat: at.lat, lng: at.lng, label: 'My current location', gps: true })
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not get your location.')
    } finally {
      setLocating(false)
    }
  }
  function pick(s: Spot) {
    saveSpot(s)
    onPick(s)
  }

  return (
    <div className="stack">
      <button type="button" className="btn" onClick={useGps} disabled={busy || locating}>
        {locating ? 'Finding you…' : "Use my phone's location"}
      </button>
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      <p className="muted small">Or pick the area you're in (the demo restaurants are here):</p>
      <ul className="plain-list" aria-label="Areas">
        {PRESETS.map((p) => {
          const on = current?.gps === false && current.label === p.label
          return (
            <li key={p.label}>
              <button type="button" className={`choice ${on ? 'on' : ''}`} aria-pressed={on} disabled={busy} onClick={() => pick({ ...p, gps: false })}>
                {p.label}
              </button>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

/** The online rider's "You are at …" line, with a way to move. */
export function SpotBar({ spot, radiusKm, onMoved }: { spot: Spot | null; radiusKm: string; onMoved: (s: Spot) => void }) {
  const queryClient = useQueryClient()
  const ref = useRef<HTMLDialogElement>(null)
  const move = useMutation({
    mutationFn: async (s: Spot) => {
      unwrap(await api.POST('/api/v1/rider/location', { body: { lat: s.lat, lng: s.lng, source: s.gps ? 'GPS' : 'MANUAL' } }))
      return s
    },
    onSuccess: (s) => {
      onMoved(s)
      ref.current?.close()
      void queryClient.invalidateQueries({ queryKey: ['rider'] })
    },
  })
  return (
    <section className="panel" aria-labelledby="spot-title">
      <div className="panel-body">
        <p className="eyebrow">You are at</p>
        <div className="row between nowrap">
          <h2 id="spot-title" className="section-title">
            {spot?.label ?? 'Your last location'}
          </h2>
          <button type="button" className="link-btn small" onClick={() => ref.current?.showModal()}>
            Change
          </button>
        </div>
        <p className="muted small">Showing packed orders at restaurants within {Number(radiusKm)} km of here.</p>
      </div>
      <dialog ref={ref} className="sheet" aria-labelledby="move-title">
        <h2 id="move-title">Where are you now?</h2>
        <SpotChooser current={spot} onPick={(s) => move.mutate(s)} busy={move.isPending} />
        {move.isError && <ErrorBox error={move.error} />}
        <button type="button" className="btn ghost" onClick={() => ref.current?.close()}>
          Close
        </button>
      </dialog>
    </section>
  )
}

/** Step 2: orders near you, live. Every trip here is already batched; taking it is first come, first served. */
export function NearbyBoard() {
  const board = useNearby(true)
  if (board.isPending) return <Loading label="Looking for orders near you" />
  if (board.isError) return <ErrorBox error={board.error} onRetry={() => board.refetch()} />
  return <BoardList board={board.data} />
}

function BoardList({ board }: { board: Board }) {
  const trips = board.restaurants.reduce((n, r) => n + r.batches.length + (r.waiting ? 1 : 0), 0)
  return (
    <section className="panel" aria-labelledby="nearby-title">
      <div className="panel-body stack">
        <div className="row between nowrap">
          <h2 id="nearby-title" className="section-title">
            Orders near you
          </h2>
          <span className="status-chip" aria-live="polite">
            {trips === 0 ? 'None yet' : `${trips} trip${trips === 1 ? '' : 's'}`}
          </span>
        </div>
        {board.restaurants.length === 0 ? (
          <>
            <p className="muted small">
              No packed orders within {Number(board.radius_km)} km right now. An order appears here as soon as the kitchen marks it ready. This list updates
              every few seconds.
            </p>
            {board.outside_range > 0 && board.nearest_outside_km && (
              <p className="notice" role="status">
                {board.outside_range} packed {board.outside_range === 1 ? 'order is' : 'orders are'} waiting further away (the nearest {board.nearest_outside_km}{' '}
                km from you). Tap <strong>Change</strong> above and pick a spot closer to the restaurants to see {board.outside_range === 1 ? 'it' : 'them'}.
              </p>
            )}
          </>
        ) : (
          board.restaurants.map((r) => (
            <article key={r.restaurant_id} className="offer-card" aria-labelledby={`r-${r.restaurant_id}`}>
              <div className="row between nowrap">
                <h3 id={`r-${r.restaurant_id}`} className="dish-name">
                  {r.name}
                </h3>
                <span className="muted small">{r.distance_km} km away</span>
              </div>
              <p className="muted small">{r.address}</p>
              <ul className="plain-list stack" aria-label={`Trips from ${r.name}`}>
                {r.waiting && <WaitingRow restaurantId={r.restaurant_id} waiting={r.waiting} />}
                {r.batches.map((t) => (
                  <TripRow key={t.batch_id} trip={t} />
                ))}
              </ul>
            </article>
          ))
        )}
        <p className="footnote">Customer addresses show after you take a trip.</p>
      </div>
    </section>
  )
}

/** Packed orders the dispatcher hasn't grouped into a trip yet (it waits up to a
 * minute or so for a second order going the same way). "Take now" groups them
 * for this rider's bag on the spot, then the trip is theirs. */
function WaitingRow({ restaurantId, waiting }: { restaurantId: string; waiting: Waiting }) {
  const queryClient = useQueryClient()
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['rider'] })
  const take = useMutation({
    mutationFn: async () =>
      unwrap(await api.POST('/api/v1/rider/restaurants/{restaurant_id}/take-ready', { params: { path: { restaurant_id: restaurantId } } })),
    onSuccess: refresh,
    onError: refresh,
  })
  const n = waiting.order_count
  return (
    <li className="trip-row">
      <div className="row between nowrap">
        <strong>{n === 1 ? '1 order ready now' : `${n} orders ready now`}</strong>
        <strong className="pay">{rupees(waiting.rider_pay)}</strong>
      </div>
      <p className="small">
        {waiting.item_count} item{waiting.item_count === 1 ? '' : 's'} · {waiting.total_distance_km} km to {n === 1 ? 'the customer' : 'the customers'} · packed{' '}
        {clock(waiting.ready_since)}
      </p>
      <p className="muted small">Not grouped into a trip yet. Take it now and it's grouped for your bag first.</p>
      {take.isError && <ErrorBox error={take.error} />}
      <button type="button" className="btn" onClick={() => take.mutate()} disabled={take.isPending}>
        {take.isPending ? 'Taking…' : 'Take now'}
      </button>
    </li>
  )
}

function TripRow({ trip }: { trip: Trip }) {
  const queryClient = useQueryClient()
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['rider'] })
  const take = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/rider/batches/{batch_id}/take', { params: { path: { batch_id: trip.batch_id } } })),
    onSuccess: refresh,
    onError: refresh, // someone else got there first: show the board as it is now
  })
  const two = trip.order_count > 1
  return (
    <li className="trip-row">
      <div className="row between nowrap">
        <strong>{two ? `${trip.order_count} orders, one trip` : '1 order'}</strong>
        <strong className="pay">{rupees(trip.rider_pay)}</strong>
      </div>
      <p className="small">
        {trip.item_count} item{trip.item_count === 1 ? '' : 's'} · {trip.total_distance_km} km to {two ? 'the customers' : 'the customer'} · deliver by{' '}
        {clock(trip.deliver_by)}
        {trip.offered_to_you && <span className="tag soft"> Offered to you</span>}
      </p>
      {take.isError && <ErrorBox error={take.error} />}
      <button type="button" className="btn" onClick={() => take.mutate()} disabled={!trip.fits_your_bag || take.isPending}>
        {!trip.fits_your_bag ? 'Too many orders for your bag' : take.isPending ? 'Taking…' : 'Take this trip'}
      </button>
    </li>
  )
}
