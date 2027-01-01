import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Suspense, useEffect, useState, type FormEvent } from 'react'
import { Outlet } from 'react-router'
import { AssistantPanel } from '../ai/AssistantPanel'
import { api, unwrap, type Schemas } from '../api/client'
import { useRiderDay } from '../api/partner'
import { useAuth } from '../auth/AuthProvider'
import { RequireRole } from '../auth/RequireRole'
import { BottomNav, ErrorBox, Loading, type NavItem } from '../components/ui'
import { rupees } from '../lib/money'
import { clock, countdown, secondsLeft, useNow } from '../lib/time'
import { ArtDefs, RegionStrip } from '../theme/Art'
import { NearbyBoard, SpotBar, SpotChooser, gpsFix, loadSpot, type Spot } from './Nearby'

type Stop = Schemas['RiderStop']
type Offer = Schemas['RiderOffer']

const NAV: NavItem[] = [
  {
    to: '/rider',
    label: 'Deliveries',
    icon: 'M5 17a2 2 0 1 0 0 .01M19 17a2 2 0 1 0 0 .01M5 17h2l3-7h5l4 7M10 10l-2-4H5',
  },
  {
    to: '/rider/earnings',
    label: 'Earnings',
    icon: 'M6 4h12M6 9h12M8 4c5 0 5 9 0 9l8 7',
  },
]
// The server treats a rider it hasn't heard from in 20 minutes as offline.
// On a trip the app reports more often, so the admin's map can draw the route.
const HEARTBEAT_MS = 30_000
const HEARTBEAT_ON_TRIP_MS = 15_000
// "The app is open". The server keeps it for 30 s, so three missed beats in a
// row and an unanswered offer goes to the next rider.
const PRESENCE_MS = 10_000

export function RiderApp() {
  const { user, logout } = useAuth()
  return (
    <div className="app rider">
      <ArtDefs />
      <RequireRole role="RIDER">
        <header className="partner-header">
          <div className="partner-header-row">
            <div className="grow">
              <p className="eyebrow">QuickServe Delivery</p>
              <h1 className="partner-name">{user?.name}</h1>
            </div>
            <AssistantPanel
              assistant="rider_help"
              title="Rider help"
              buttonLabel="Ask for help"
              buttonClass="btn ghost small-btn"
              intro="Ask about your pay, the trip you're on, or why offers aren't coming. I only see your own deliveries."
              footnote="Answers come from your own QuickServe deliveries. I can't change anything: going online, offers and trips stay buttons in the app."
            />
            <button type="button" className="link-btn small" onClick={() => void logout()}>
              Log out
            </button>
          </div>
          <RegionStrip region="plain" height={10} />
        </header>
        <Suspense fallback={<Loading />}>
          <Outlet />
        </Suspense>
        <BottomNav items={NAV} label="Delivery" />
      </RequireRole>
    </div>
  )
}

/** Google Maps directions to a point. Opens the Maps app on a phone. */
function mapsLink(lat: string | null | undefined, lng: string | null | undefined, fallback: string): string {
  const destination = lat && lng ? `${lat},${lng}` : fallback
  return `https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(destination)}`
}

/** While online, tell the server the app is open. Browsers slow timers down in a
 * hidden tab, so a beat also goes out the moment the rider comes back to it. */
function usePresence(online: boolean) {
  useEffect(() => {
    if (!online) return
    const beat = () => void api.POST('/api/v1/rider/heartbeat').catch(() => undefined) // offline: the next one retries
    const onShow = () => {
      if (document.visibilityState === 'visible') beat()
    }
    beat()
    const t = setInterval(beat, PRESENCE_MS)
    document.addEventListener('visibilitychange', onShow)
    return () => {
      clearInterval(t)
      document.removeEventListener('visibilitychange', onShow)
    }
  }, [online])
}

/** While online, tell the server where we are every 30 s (15 s on a trip).
 * Silent for 20 minutes counts as offline (usePresence is the quick check). A rider who picked an area (not GPS) stays at that spot
 * until they change it. Returns when the location was last sent, for the
 * "location shared" note: sharing is never hidden from the rider. */
function useHeartbeat(online: boolean, onTrip: boolean, spot: Spot | null): Date | null {
  const [sentAt, setSentAt] = useState<Date | null>(null)
  useEffect(() => {
    if (!online || !spot) return
    const beat = async () => {
      const fix = spot.gps ? await gpsFix().catch(() => null) : null
      const body = fix
        ? { lat: fix.lat, lng: fix.lng, source: 'GPS' as const, accuracy_m: fix.accuracy }
        : { lat: spot.lat, lng: spot.lng, source: 'MANUAL' as const } // no fix: the chosen spot, labelled as such
      const r = await api.POST('/api/v1/rider/location', { body })
      if (!r.error) setSentAt(new Date())
    }
    void beat()
    const t = setInterval(() => void beat(), onTrip ? HEARTBEAT_ON_TRIP_MS : HEARTBEAT_MS)
    return () => clearInterval(t)
  }, [online, onTrip, spot])
  return sentAt
}

/** "Your location is shared…": always visible while it is. */
function SharingNote({ sentAt }: { sentAt: Date | null }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 5_000)
    return () => clearInterval(t)
  }, [])
  const seconds = sentAt ? Math.max(0, Math.round((now - sentAt.getTime()) / 1000)) : null
  return (
    <p className="sharing-note muted" role="status">
      Location shared with QuickServe while you're online or delivering
      {seconds !== null && ` · last sent ${seconds < 60 ? `${seconds}s` : `${Math.round(seconds / 60)} min`} ago`}. Kept 30 days.
    </p>
  )
}

export function RiderHome() {
  const day = useRiderDay()
  const [spot, setSpot] = useState<Spot | null>(loadSpot)
  const onTrip = (day.data?.active.length ?? 0) > 0
  usePresence((day.data?.online ?? false) || onTrip)
  const sentAt = useHeartbeat((day.data?.online ?? false) || onTrip, onTrip, spot)

  if (day.isPending) return <Loading label="Checking your deliveries" />
  if (day.isError) return <ErrorBox error={day.error} onRetry={() => day.refetch()} />
  const d = day.data
  if (d.active.length > 0)
    return (
      <>
        <SharingNote sentAt={sentAt} />
        <ActiveBatch stops={d.active} />
      </>
    )
  if (d.account_status !== 'ACTIVE' && !d.online) return <NotActive status={d.account_status} />
  if (!d.online) return <Offline spot={d.location ? spot : null} onSpot={setSpot} />
  return (
    <main className="stack">
      <SharingNote sentAt={sentAt} />
      <SpotBar spot={spot} radiusKm={d.pickup_radius_km} onMoved={setSpot} />
      {d.offer && <OfferCard offer={d.offer} />}
      <NearbyBoard />
      <GoOffline />
    </main>
  )
}

function useGoOnline(onDone: (s: Spot | null) => void) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (s: Spot | null) => {
      unwrap(
        await api.PUT('/api/v1/rider/status', {
          body: { online: true, location: s ? { lat: s.lat, lng: s.lng } : null },
        }),
      )
      return s
    },
    onSuccess: (s) => {
      onDone(s)
      void queryClient.invalidateQueries({ queryKey: ['rider'] })
    },
  })
}

function GoOffline() {
  const queryClient = useQueryClient()
  const change = useMutation({
    mutationFn: async () => unwrap(await api.PUT('/api/v1/rider/status', { body: { online: false, location: null } })),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['rider'] }),
  })
  return (
    <>
      {change.isError && <ErrorBox error={change.error} />}
      <button type="button" className="link-btn small" onClick={() => change.mutate()} disabled={change.isPending}>
        {change.isPending ? 'Going offline…' : 'Go offline'}
      </button>
    </>
  )
}

const NOT_ACTIVE: Record<Exclude<Schemas['RiderAccountStatus'], 'ACTIVE'>, { title: string; body: string }> = {
  PENDING_VERIFICATION: {
    title: 'Your account is being verified',
    body: "QuickServe is checking your documents. You'll be able to go online and take deliveries as soon as they're approved.",
  },
  SUSPENDED: {
    title: 'Your account is suspended',
    body: "You can't take deliveries for now. Please contact QuickServe support to find out why and what happens next.",
  },
  DEACTIVATED: {
    title: 'Your account is deactivated',
    body: 'Your delivery history and earnings are kept. Contact QuickServe support if you want to ride again.',
  },
}

/** A rider who isn't allowed to work yet (or any more) is told why, instead of being asked where they are. */
function NotActive({ status }: { status: Exclude<Schemas['RiderAccountStatus'], 'ACTIVE'> }) {
  const t = NOT_ACTIVE[status]
  return (
    <main className="stack">
      <section className="panel" aria-labelledby="not-active-title">
        <div className="panel-body stack">
          <h2 id="not-active-title" className="section-title">
            {t.title}
          </h2>
          <p>{t.body}</p>
        </div>
      </section>
    </main>
  )
}

/** Offline: step 1 is saying where you are; choosing it puts you online there. */
function Offline({ spot, onSpot }: { spot: Spot | null; onSpot: (s: Spot) => void }) {
  const online = useGoOnline((s) => s && onSpot(s))
  return (
    <main className="stack">
      <section className="panel" aria-labelledby="offline-title">
        <div className="panel-body stack">
          <p className="eyebrow">You're offline</p>
          <h2 id="offline-title" className="section-title">
            Where are you right now?
          </h2>
          <p className="muted small">
            You'll see packed orders at restaurants near this spot, and can take one. Your location is shared only while you're online.
          </p>
          {spot && (
            <button type="button" className="btn big" onClick={() => online.mutate(spot)} disabled={online.isPending}>
              {online.isPending ? 'Going online…' : `Go online at ${spot.label}`}
            </button>
          )}
          <SpotChooser current={spot} onPick={(s) => online.mutate(s)} busy={online.isPending} />
          {online.isError && <ErrorBox error={online.error} />}
        </div>
      </section>
    </main>
  )
}

function OfferCard({ offer }: { offer: Offer }) {
  const queryClient = useQueryClient()
  const now = useNow(1_000)
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['rider'] })
  const answer = useMutation({
    mutationFn: async (yes: boolean) => {
      const params = {
        params: { path: { assignment_id: offer.assignment_id } },
      }
      return yes
        ? unwrap(await api.POST('/api/v1/rider/offers/{assignment_id}/accept', params))
        : unwrap(
            await api.POST('/api/v1/rider/offers/{assignment_id}/reject', {
              ...params,
              body: { reason: null },
            }),
          )
    },
    onSuccess: refresh,
    onError: refresh, // expired or taken: show the screen as it is now
  })
  const left = secondsLeft(offer.expires_at, now)
  const two = offer.order_count > 1
  return (
    <article className="job-card" aria-labelledby="offer-title">
      <p className="eyebrow">{two ? `New trip · ${offer.order_count} orders` : 'New order'}</p>
      <div className="row between nowrap">
        <h2 id="offer-title" className="dish-name">
          {offer.restaurant_name}
        </h2>
        <strong className="pay">{rupees(offer.rider_pay)}</strong>
      </div>
      <p className="muted small">{offer.restaurant_address}</p>
      <p className="small">
        {offer.item_count} item{offer.item_count === 1 ? '' : 's'} · {offer.total_distance_km} km to {two ? 'the customers' : 'the customer'} · deliver by{' '}
        {clock(offer.deliver_by)}
      </p>
      <p className="muted small">You see the address{two ? 'es' : ''} after you accept.</p>
      {answer.isError && <ErrorBox error={answer.error} />}
      <button type="button" className="btn big" onClick={() => answer.mutate(true)} disabled={answer.isPending || left <= 0}>
        {left > 0 ? `Accept · ${countdown(offer.expires_at, now)}` : 'Offer expired'}
      </button>
      <button type="button" className="link-btn small" onClick={() => answer.mutate(false)} disabled={answer.isPending}>
        Not this one
      </button>
    </article>
  )
}

function ActiveBatch({ stops }: { stops: Stop[] }) {
  const queryClient = useQueryClient()
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['rider'] })
  const first = stops[0]
  const toCollect = stops.filter((s) => s.status !== 'OUT_FOR_DELIVERY')
  const pickedUp = toCollect.length === 0
  const allReady = toCollect.every((s) => s.status === 'READY')
  const next = stops.find((s) => s.status === 'OUT_FOR_DELIVERY')

  const pickUp = useMutation({
    mutationFn: async () => {
      // One tap for the whole bag: each order moves to OUT_FOR_DELIVERY.
      for (const s of toCollect)
        unwrap(
          await api.PATCH('/api/v1/orders/{order_id}/status', {
            params: { path: { order_id: s.id } },
            body: { status: 'OUT_FOR_DELIVERY' },
          }),
        )
    },
    onSuccess: refresh,
    onError: refresh,
  })
  const giveBack = useMutation({
    mutationFn: async () => unwrap(await api.POST('/api/v1/rider/batch/give-back')),
    onSuccess: refresh,
  })
  if (!first) return null

  return (
    <main className="stack">
      <ol className="steps" aria-label="Delivery progress">
        <li className={pickedUp ? 'done' : 'now'} aria-current={pickedUp ? undefined : 'step'}>
          Pick up from {first.restaurant_name}
        </li>
        {stops.map((s) => (
          <li key={s.id} className={s === next ? 'now' : ''} aria-current={s === next ? 'step' : undefined}>
            {stops.length > 1 ? `Stop ${s.sequence}` : 'Deliver to the customer'}
          </li>
        ))}
      </ol>

      {!pickedUp ? (
        <section className="panel job-step" aria-labelledby="pickup-title">
          <div className="panel-body">
            <h2 id="pickup-title" className="section-title">
              {first.restaurant_name}
            </h2>
            <p>{first.restaurant_address}</p>
            <a
              className="btn ghost"
              href={mapsLink(first.restaurant_latitude, first.restaurant_longitude, first.restaurant_address)}
              target="_blank"
              rel="noopener noreferrer"
            >
              Directions to the restaurant
            </a>
            <p className="small">
              {stops.length > 1 ? `${stops.length} orders · ` : ''}
              {stops.reduce((n, s) => n + s.item_count, 0)} items · you earn <strong>{rupees(stops.reduce((n, s) => n + Number(s.rider_pay ?? 0), 0))}</strong>
            </p>
            {allReady ? (
              <p className="notice small">{stops.length > 1 ? 'Both orders are packed and waiting.' : 'The food is packed and waiting.'}</p>
            ) : (
              <p className="muted small">The kitchen is still finishing. You can pick up once it's marked ready.</p>
            )}
            {pickUp.isError && <ErrorBox error={pickUp.error} />}
            <button type="button" className="btn big" disabled={!allReady || pickUp.isPending} onClick={() => pickUp.mutate()}>
              {stops.length > 1 ? "I've picked up both" : "I've picked it up"}
            </button>
            <button type="button" className="link-btn small" onClick={() => giveBack.mutate()} disabled={giveBack.isPending}>
              I can't do this delivery
            </button>
            {giveBack.isError && <ErrorBox error={giveBack.error} />}
          </div>
        </section>
      ) : (
        next && <DropOff key={next.id} stop={next} total={stops.length} onDone={refresh} />
      )}
    </main>
  )
}

function DropOff({ stop, total, onDone }: { stop: Stop; total: number; onDone: () => void }) {
  const [code, setCode] = useState('')
  const status = useMutation({
    mutationFn: async () =>
      unwrap(
        await api.PATCH('/api/v1/orders/{order_id}/status', {
          params: { path: { order_id: stop.id } },
          body: { status: 'DELIVERED', delivery_code: code },
        }),
      ),
    onSuccess: () => {
      setCode('')
      onDone()
    },
  })
  function deliver(e: FormEvent) {
    e.preventDefault()
    status.mutate()
  }
  return (
    <section className="panel job-step" aria-labelledby="drop-title">
      <div className="panel-body">
        <h2 id="drop-title" className="section-title">
          {total > 1 ? `Stop ${stop.sequence} of ${total}: deliver to` : 'Deliver to'}
        </h2>
        <p>{stop.delivery_address}</p>
        {stop.deliver_by && <p className="muted small">Promised by {clock(stop.deliver_by)}</p>}
        <a
          className="btn ghost"
          href={mapsLink(stop.delivery_latitude, stop.delivery_longitude, stop.delivery_address)}
          target="_blank"
          rel="noopener noreferrer"
        >
          Directions to the customer
        </a>
        <form className="form" onSubmit={deliver}>
          <label htmlFor="delivery-code">Customer's 4-digit delivery code</label>
          <input
            id="delivery-code"
            className="code-input"
            inputMode="numeric"
            autoComplete="one-time-code"
            pattern="[0-9]{4}"
            maxLength={4}
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 4))}
            aria-describedby="code-hint"
          />
          <p id="code-hint" className="muted small">
            Ask for it at the door, after you hand over the food. A wrong code is counted; 5 wrong codes lock the order.
          </p>
          {status.isError && <ErrorBox error={status.error} />}
          <button type="submit" className="btn big" disabled={code.length !== 4 || status.isPending}>
            {status.isPending ? 'Checking…' : 'Mark delivered'}
          </button>
        </form>
      </div>
    </section>
  )
}

export function EarningsPage() {
  const day = useRiderDay()
  if (day.isPending) return <Loading />
  if (day.isError) return <ErrorBox error={day.error} onRetry={() => day.refetch()} />
  return (
    <main className="stack">
      <section className="panel payout" aria-labelledby="earn-title">
        <div className="panel-body">
          <p className="eyebrow">Today</p>
          <h2 id="earn-title" className="payout-amount">
            {rupees(day.data.earnings_today)}
          </h2>
          <p className="muted">
            {day.data.deliveries_today} deliver
            {day.data.deliveries_today === 1 ? 'y' : 'ies'}
          </p>
          <p className="small">
            Your rating:{' '}
            {day.data.rating ? (
              <>
                <strong>{day.data.rating}★</strong> from {day.data.rating_count} customers
              </>
            ) : day.data.rating_count > 0 ? (
              `${day.data.rating_count} so far (an average shows after a few more)`
            ) : (
              'no ratings yet'
            )}
          </p>
        </div>
      </section>
      <ul className="plain-list" aria-label="Today's deliveries">
        {day.data.delivered_today.map((j) => (
          <li key={j.id} className="offer-card">
            <span className="row between">
              <strong>{j.restaurant_name}</strong>
              <strong>{rupees(j.rider_pay)}</strong>
            </span>
            <span className="muted small">
              {clock(j.created_at)} · {j.distance_km} km
            </span>
          </li>
        ))}
      </ul>
      <p className="footnote">Pay per order: a base amount plus an amount per km, shown before you accept. Example rates, not any platform's real ones.</p>
    </main>
  )
}
