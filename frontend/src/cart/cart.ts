/**
 * The cart: a pure reducer, so its rules are easy to test without a browser.
 *
 * Two places it can live (see CartProvider):
 *  - a GUEST cart in this browser (localStorage), for someone not logged in;
 *  - a customer's cart on the SERVER (PostgreSQL), the same on every device.
 *    Then each line also carries what the server found when it last checked:
 *    sold out, fewer left, switched off, a new price.
 *
 * Either way it's a draft: nothing is reserved until the order is placed, and
 * the server's quote is the only real bill.
 */
import type { Schemas } from '../api/client'
import { fromPaise, toPaise } from '../lib/money'
import { regionFor, type Region } from '../theme/regions'

export const MAX_QTY = 20 // the API allows 50; a food cart rarely needs more than this per dish

export type LineStatus = Schemas['LineStatus']

export interface CartLine {
  menuItemId: string
  name: string
  price: string // decimal string, as the API sends it (the CURRENT price for a server line)
  isVeg: boolean
  qty: number
  // Server cart only:
  lineId?: string
  status?: LineStatus
  available?: number | null
  priceWhenAdded?: string
  priceChanged?: boolean
  message?: string | null
}

export interface CartRestaurant {
  id: string
  name: string
  region: Region
  isOpen?: boolean
}

export interface CartState {
  restaurant: CartRestaurant | null
  lines: CartLine[]
  // Server cart only: the result of the server's last check.
  server?: { version: number; canCheckout: boolean; problems: string[]; checkedAt: string }
}

export type CartAction =
  | { type: 'add'; restaurant: CartRestaurant; item: Omit<CartLine, 'qty'> }
  | { type: 'remove'; menuItemId: string } // one fewer
  | { type: 'setQty'; menuItemId: string; qty: number }
  | { type: 'removeLine'; menuItemId: string }
  | { type: 'clear' }

export const EMPTY: CartState = { restaurant: null, lines: [] }

/** Orders come from one restaurant, like on Swiggy and Zomato: one kitchen, one rider. */
export function isOtherRestaurant(state: CartState, restaurantId: string): boolean {
  return state.restaurant !== null && state.lines.length > 0 && state.restaurant.id !== restaurantId
}

export function cartReducer(state: CartState, action: CartAction): CartState {
  switch (action.type) {
    case 'add': {
      // Adding from another restaurant starts a new cart. The screen asks first.
      const base = isOtherRestaurant(state, action.restaurant.id) ? EMPTY : state
      const existing = base.lines.find((l) => l.menuItemId === action.item.menuItemId)
      const lines = existing
        ? base.lines.map((l) => (l === existing ? { ...l, qty: Math.min(MAX_QTY, l.qty + 1) } : l))
        : [...base.lines, { ...action.item, qty: 1 }]
      return { restaurant: action.restaurant, lines }
    }
    case 'remove': {
      const lines = state.lines
        .map((l) => (l.menuItemId === action.menuItemId ? { ...l, qty: l.qty - 1 } : l))
        .filter((l) => l.qty > 0)
      return lines.length ? { ...state, lines } : EMPTY
    }
    case 'setQty': {
      const qty = Math.max(0, Math.min(MAX_QTY, action.qty))
      const lines = state.lines.map((l) => (l.menuItemId === action.menuItemId ? { ...l, qty } : l)).filter((l) => l.qty > 0)
      return lines.length ? { ...state, lines } : EMPTY
    }
    case 'removeLine': {
      const lines = state.lines.filter((l) => l.menuItemId !== action.menuItemId)
      return lines.length ? { ...state, lines } : EMPTY
    }
    case 'clear':
      return EMPTY
  }
}

/** The server's answer as the screens see it. */
export function fromServer(out: Schemas['CartOut']): CartState {
  return {
    restaurant: out.restaurant
      ? { id: out.restaurant.id, name: out.restaurant.name, region: regionFor(out.restaurant.cuisines), isOpen: out.restaurant.is_open }
      : null,
    lines: out.items.map((i) => ({
      menuItemId: i.menu_item_id,
      name: i.name,
      price: i.unit_price,
      isVeg: i.is_veg,
      qty: i.quantity,
      lineId: i.id,
      status: i.status,
      available: i.available,
      priceWhenAdded: i.price_when_added,
      priceChanged: i.price_changed,
      message: i.message,
    })),
    server: { version: out.version, canCheckout: out.can_checkout, problems: out.problems, checkedAt: out.checked_at },
  }
}

/** Can this line be ordered as it is? A guest line hasn't been checked yet, so it counts. */
export function orderable(line: CartLine): boolean {
  return line.status === undefined || line.status === 'AVAILABLE'
}

export function itemCount(state: CartState): number {
  return state.lines.reduce((n, l) => n + l.qty, 0)
}

/** Sum in whole paise, so 0.1 + 0.2 problems can't creep into the estimate.
 *  Only lines that can be ordered: a sold-out dish isn't part of what you'll pay. */
export function estimatedItemTotal(state: CartState): string {
  return fromPaise(state.lines.filter(orderable).reduce((sum, l) => sum + toPaise(l.price) * l.qty, 0))
}

export function qtyOf(state: CartState, menuItemId: string): number {
  return state.lines.find((l) => l.menuItemId === menuItemId)?.qty ?? 0
}
