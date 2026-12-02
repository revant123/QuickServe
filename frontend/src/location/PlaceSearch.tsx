import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, unwrap, type Schemas } from '../api/client'
import type { Place } from './location'

type Found = Schemas['PlaceOut']

function useDebounced<T>(value: T, ms = 250): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

/** The cities that have QuickServe stores (busiest first), as places to start from. */
export function useCities() {
  return useQuery({
    queryKey: ['locations', 'cities'],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/locations/cities', { signal })),
    staleTime: 10 * 60_000,
  })
}

export const toPlace = (p: Found): Place => ({ lat: Number(p.latitude), lng: Number(p.longitude), label: `${p.area}, ${p.district} ${p.pincode}` })

/**
 * "Pincode or area": any of India's ~19,300 pincodes (Department of Posts'
 * directory), or an area, district or state name. Typos are tolerated.
 */
export function PlaceSearch({ onPick, current, disabled = false }: { onPick: (p: Place) => void; current?: string; disabled?: boolean }) {
  const [text, setText] = useState('')
  const q = useDebounced(text.trim())
  const found = useQuery({
    queryKey: ['locations', 'search', q],
    enabled: q.length >= 2,
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/locations/search', { params: { query: { q, limit: 8 } }, signal })),
    staleTime: 60 * 60_000,
  })
  const cities = useCities()
  return (
    <div className="stack place-search">
      <label htmlFor="place-q" className="strong">
        Pincode or area
      </label>
      <input
        id="place-q"
        type="search"
        inputMode="search"
        autoComplete="postal-code"
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="e.g. 560034, Koramangala, Leh"
        disabled={disabled}
      />
      {q.length >= 2 && found.isSuccess && found.data.length === 0 && <p className="muted small">No pincode or area matches “{q}”.</p>}
      {found.isError && <p className="form-error">Couldn't search right now. Try a city below.</p>}
      {found.data && found.data.length > 0 && (
        <ul className="plain-list" aria-label="Matching places">
          {found.data.map((p) => (
            <li key={p.pincode}>
              <button type="button" className="choice" disabled={disabled} onClick={() => onPick(toPlace(p))}>
                <strong>{p.pincode}</strong> {p.area}, {p.district}, {p.state}
                {p.approximate && <span className="muted small"> · approximate location</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
      {q.length < 2 && cities.data && cities.data.length > 0 && (
        <>
          <p className="muted small">Cities with QuickServe stores:</p>
          <ul className="chips city-chips" aria-label="Cities">
            {cities.data.map((c) => {
              const label = `${c.city}${c.state ? `, ${c.state}` : ''}`
              return (
                <li key={c.city}>
                  <button
                    type="button"
                    className="chip"
                    aria-pressed={current === label}
                    disabled={disabled}
                    onClick={() => onPick({ lat: Number(c.latitude), lng: Number(c.longitude), label })}
                  >
                    {c.city} <span className="muted small">({c.stores})</span>
                  </button>
                </li>
              )
            })}
          </ul>
        </>
      )}
    </div>
  )
}
