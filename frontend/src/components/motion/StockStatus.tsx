import './partner.css'

// Partner screens only. Import this file by path, not from './index'.

// Same threshold as the customers' "Only N left" badge on the server
// (LOW_STOCK_THRESHOLD in app/modules/menu/service.py). Display only.
export const LOW_STOCK = 5

export type StockLevel = 'out' | 'low' | 'ok'

export function stockLevel(available: number): StockLevel {
  if (available <= 0) return 'out'
  if (available <= LOW_STOCK) return 'low'
  return 'ok'
}

const WORDS: Record<StockLevel, string> = { out: 'Sold out', low: 'Running low', ok: 'In stock' }

/** A coloured dot with a word, so colour is never the only signal. */
export function StockStatus({ available }: { available: number }) {
  const level = stockLevel(available)
  return (
    <span className={`stock-status ${level}`}>
      <span className="stock-dot" aria-hidden="true" />
      {WORDS[level]}
    </span>
  )
}
