import type { Schemas } from '../api/client'

type Line = Partial<Schemas['CartLineOut']> & { menu_item_id: string; name: string; quantity: number; unit_price: string }

/** A server cart (GET /api/v1/cart) for tests. Lines default to available, unchanged prices. */
export function serverCart(lines: Line[], extra: Partial<Schemas['CartOut']> = {}): Schemas['CartOut'] {
  const items = lines.map((l, i) => ({
    id: `line-${i + 1}`,
    is_veg: true,
    price_when_added: l.unit_price,
    price_changed: false,
    line_total: (Number(l.unit_price) * l.quantity).toFixed(2),
    status: 'AVAILABLE' as const,
    available: null,
    message: null,
    added_at: '2026-11-27T10:00:00Z',
    ...l,
  }))
  const problems = items.filter((i) => i.status !== 'AVAILABLE').map((i) => `${i.name}: ${i.message ?? 'not available'}`)
  return {
    version: 1,
    restaurant: lines.length ? { id: 'r1', name: 'Pal Dhaba', cuisines: ['Punjabi'], is_open: true } : null,
    items,
    item_count: items.reduce((n, i) => n + i.quantity, 0),
    subtotal: items
      .filter((i) => i.status === 'AVAILABLE')
      .reduce((s, i) => s + Number(i.unit_price) * i.quantity, 0)
      .toFixed(2),
    can_checkout: lines.length > 0 && problems.length === 0,
    problems,
    checked_at: '2026-11-29T10:00:00Z',
    ...extra,
  }
}

export const CUSTOMER = { id: 'u1', name: 'Demo Customer', email: 'c@x.dev', role: 'CUSTOMER' }

export function loginAsCustomer() {
  sessionStorage.setItem('qs.token', 'test-token')
}
