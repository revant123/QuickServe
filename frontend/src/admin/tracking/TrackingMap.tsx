/**
 * The live map: Leaflet drawing OpenStreetMap tiles.
 *
 * External dependency: the tiles come from tile.openstreetmap.org (the CSP's
 * img-src allows that host for pictures only). OSM's tile policy asks for the
 * attribution below and light, interactive use, which an admin screen is;
 * a busy production service would run or rent its own tile server.
 *
 * Only circle markers and lines are drawn, so Leaflet's marker images are never
 * needed. This file (and Leaflet, ~40 KB gzipped) loads only when an admin opens
 * the tracking page.
 */
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { useEffect, useRef } from 'react'
import type { TrackDetail, TrackedRider } from './api'

const CHANDIGARH: L.LatLngTuple = [30.7333, 76.7794]
const COLOURS = { trip: '#1f6f43', idle: '#2b5c8a', lost: '#9a9a9a', alert: '#b3261e', planned: '#6E1423', actual: '#1f6f43' }

function riderColour(r: TrackedRider): string {
  if (r.tracking_lost) return COLOURS.lost
  if (r.open_alerts > 0) return COLOURS.alert
  return r.trip ? COLOURS.trip : COLOURS.idle
}

export default function TrackingMap({
  riders,
  detail,
  selectedId,
  onSelect,
}: {
  riders: TrackedRider[]
  detail: TrackDetail | null
  selectedId: string | null
  onSelect: (id: string) => void
}) {
  const box = useRef<HTMLDivElement>(null)
  const map = useRef<L.Map | null>(null)
  const riderLayer = useRef<L.LayerGroup | null>(null)
  const routeLayer = useRef<L.LayerGroup | null>(null)
  const fitted = useRef<string | null>(null)

  useEffect(() => {
    if (!box.current) return
    const m = L.map(box.current, { zoomControl: true }).setView(CHANDIGARH, 13)
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    }).addTo(m)
    riderLayer.current = L.layerGroup().addTo(m)
    routeLayer.current = L.layerGroup().addTo(m)
    map.current = m
    return () => {
      m.remove()
      map.current = null
    }
  }, [])

  // Every rider on a shift: a dot coloured by what they're doing.
  useEffect(() => {
    const layer = riderLayer.current
    if (!layer || !map.current) return
    layer.clearLayers()
    const placed: L.LatLngTuple[] = []
    for (const r of riders) {
      if (!r.location) continue
      const at: L.LatLngTuple = [r.location.lat, r.location.lng]
      placed.push(at)
      const chosen = r.user_id === selectedId
      L.circleMarker(at, {
        radius: chosen ? 10 : 7,
        color: chosen ? '#000' : '#fff',
        weight: 2,
        fillColor: riderColour(r),
        fillOpacity: r.location_source === 'MANUAL' ? 0.45 : 0.95,
      })
        .bindTooltip(`${r.name}${r.trip ? ' · on a delivery' : ''}`)
        .on('click', () => onSelect(r.user_id))
        .addTo(layer)
      // How sure the phone is: its own accuracy circle.
      if (chosen && r.accuracy_m) L.circle(at, { radius: r.accuracy_m, color: riderColour(r), weight: 1, fillOpacity: 0.08 }).addTo(layer)
    }
    if (fitted.current === null && placed.length > 0) {
      map.current.fitBounds(L.latLngBounds(placed).pad(0.2), { maxZoom: 15 })
      fitted.current = 'all'
    }
  }, [riders, selectedId, onSelect])

  // The chosen rider: planned route (dashed), the route actually taken (solid),
  // the restaurant, each door, and where alerts were noticed.
  useEffect(() => {
    const layer = routeLayer.current
    if (!layer || !map.current) return
    layer.clearLayers()
    if (!detail || detail.user_id !== selectedId) return
    const bounds: L.LatLngTuple[] = []
    if (detail.planned_route.length > 1) {
      const planned = detail.planned_route.map((p) => [p.lat, p.lng] as L.LatLngTuple)
      L.polyline(planned, { color: COLOURS.planned, weight: 3, dashArray: '6 8', opacity: 0.8 }).bindTooltip('Planned route (straight lines)').addTo(layer)
      bounds.push(...planned)
    }
    if (detail.actual_route.length > 1) {
      const actual = detail.actual_route.map((p) => [p.lat, p.lng] as L.LatLngTuple)
      L.polyline(actual, { color: COLOURS.actual, weight: 4, opacity: 0.85 }).bindTooltip('Route actually taken').addTo(layer)
      bounds.push(...actual)
    }
    if (detail.trip) {
      const pickup: L.LatLngTuple = [detail.trip.pickup.lat, detail.trip.pickup.lng]
      L.circleMarker(pickup, { radius: 9, color: '#fff', weight: 2, fillColor: COLOURS.planned, fillOpacity: 1 }).bindTooltip(`Pickup: ${detail.trip.restaurant}`).addTo(layer)
      for (const s of detail.trip.stops) {
        L.marker([s.drop.lat, s.drop.lng], {
          icon: L.divIcon({ className: 'map-stop', html: `<span>${s.sequence}</span>`, iconSize: [22, 22] }),
        })
          .bindTooltip(`Drop ${s.sequence}${s.status === 'DELIVERED' ? ' · delivered' : ''}`)
          .addTo(layer)
      }
      bounds.push(pickup)
    }
    for (const a of detail.alerts) {
      if (a.location && (a.status === 'OPEN' || a.status === 'INVESTIGATING')) {
        L.circleMarker([a.location.lat, a.location.lng], { radius: 6, color: COLOURS.alert, weight: 2, fillOpacity: 0 }).bindTooltip(a.summary).addTo(layer)
      }
    }
    if (fitted.current !== detail.user_id && bounds.length > 0) {
      map.current.fitBounds(L.latLngBounds(bounds).pad(0.25), { maxZoom: 16 })
      fitted.current = detail.user_id
    }
  }, [detail, selectedId])

  return <div ref={box} className="tracking-map" role="region" aria-label="Map of riders on shift" />
}
