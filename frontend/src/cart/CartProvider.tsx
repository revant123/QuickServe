/**
 * Where the cart lives, and how it stays right.
 *
 * - Not logged in (or a staff account): a GUEST cart in this browser's
 *   localStorage ("qs.cart"), exactly as before.
 * - Logged in as a customer: the cart is on the SERVER (GET /api/v1/cart). Every
 *   change is an API call, so the cart follows you to another device, survives
 *   logout and waits for days. The browser keeps no copy of its own.
 * - Logging in with a guest cart: it's merged into the saved one (POST
 *   /cart/merge), and only removed from this browser once the server has it.
 *   Carts from two restaurants: the customer chooses which to keep.
 *
 * Staying right while you tap fast:
 * - Each tap updates the screen at once (optimistic), then calls the API.
 * - Cart calls run one at a time, in tap order (TanStack Query mutation scope).
 * - The server's answer is shown only when no newer tap is still waiting, so
 *   the count doesn't flicker back.
 * - Every server cart has a version. An answer with an older version than the
 *   one on screen (say a slow refresh that started before your tap) is ignored.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { createContext, useCallback, useContext, useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from 'react'
import { api, unwrap, type Schemas } from '../api/client'
import { useAuth } from '../auth/AuthProvider'
import { MergeCartDialog } from '../components/MergeCartDialog'
import { cartReducer, EMPTY, fromServer, isOtherRestaurant, MAX_QTY, type CartAction, type CartState } from './cart'

const GUEST_KEY = 'qs.cart'
type ServerCart = Schemas['CartOut']
type Op =
  | { kind: 'add'; menuItemId: string; replace: boolean }
  | { kind: 'set'; menuItemId: string; qty: number }
  | { kind: 'removeLine'; menuItemId: string }
  | { kind: 'clear' }
  | { kind: 'acknowledge' }

function loadGuest(): CartState {
  try {
    const saved = JSON.parse(localStorage.getItem(GUEST_KEY) ?? 'null') as CartState | null
    if (saved && Array.isArray(saved.lines)) return { restaurant: saved.restaurant, lines: saved.lines }
  } catch {
    /* a broken saved cart is just an empty cart */
  }
  return EMPTY
}

/** What the screen shows right after a tap, before the server answers. */
function optimistic(prev: ServerCart | undefined, action: CartAction): ServerCart | undefined {
  if (!prev) return prev
  const at = new Date().toISOString()
  let items = prev.items
  let restaurant = prev.restaurant
  switch (action.type) {
    case 'add': {
      if (isOtherRestaurant(fromServer(prev), action.restaurant.id)) items = []
      const found = items.find((i) => i.menu_item_id === action.item.menuItemId)
      items = found
        ? items.map((i) => (i === found ? { ...i, quantity: Math.min(MAX_QTY, i.quantity + 1) } : i))
        : [
            ...items,
            {
              id: `pending-${action.item.menuItemId}`,
              menu_item_id: action.item.menuItemId,
              name: action.item.name,
              is_veg: action.item.isVeg,
              quantity: 1,
              unit_price: action.item.price,
              price_when_added: action.item.price,
              price_changed: false,
              line_total: action.item.price,
              status: 'AVAILABLE',
              available: null,
              message: null,
              added_at: at,
            },
          ]
      restaurant = restaurant && restaurant.id === action.restaurant.id ? restaurant : { id: action.restaurant.id, name: action.restaurant.name, cuisines: [], is_open: true }
      break
    }
    case 'remove':
    case 'setQty': {
      items = items
        .map((i) => {
          if (i.menu_item_id !== action.menuItemId) return i
          const quantity = action.type === 'remove' ? i.quantity - 1 : action.qty
          // Fewer than are left fixes a "limited" line right away.
          const fixed = i.status === 'LIMITED' && i.available !== null && quantity <= i.available
          return { ...i, quantity, status: fixed ? 'AVAILABLE' : i.status }
        })
        .filter((i) => i.quantity > 0)
      break
    }
    case 'removeLine':
      items = items.filter((i) => i.menu_item_id !== action.menuItemId)
      break
    case 'clear':
      items = []
      break
  }
  return { ...prev, items, restaurant: items.length ? restaurant : null, item_count: items.reduce((n, i) => n + i.quantity, 0) }
}

interface CartApi {
  cart: CartState
  dispatch: (action: CartAction) => void
  /** 'server' for a logged-in customer, 'guest' otherwise. */
  mode: 'guest' | 'server'
  /** The first load of a server cart. */
  loading: boolean
  /** Loading the cart failed, or the last change was refused (for example "Only 2 left"). */
  error: unknown
  clearError: () => void
  /** Ask the server to check stock and prices now (the checkout page does this on the way in). */
  revalidate: () => Promise<void>
  /** The customer has seen the new prices: stop flagging them. */
  acknowledgePrices: () => void
  /** After merging a guest cart: what happened, in a sentence. */
  notice: string | null
  dismissNotice: () => void
}

const Ctx = createContext<CartApi | null>(null)

export function CartProvider({ children }: { children: ReactNode }) {
  const { loggedIn, user } = useAuth()
  const serverMode = loggedIn && user?.role === 'CUSTOMER'
  const queryClient = useQueryClient()
  const key = useMemo(() => ['cart', user?.id ?? 'none'], [user?.id])

  // ---------- guest cart (localStorage) ----------
  const [guest, guestDispatch] = useReducer(cartReducer, undefined, loadGuest)
  useEffect(() => {
    try {
      localStorage.setItem(GUEST_KEY, JSON.stringify(guest))
    } catch {
      /* not saved; still works for this visit */
    }
  }, [guest])

  // ---------- server cart ----------
  const newest = useRef(-1) // the highest version this tab has seen
  const accept = useCallback(
    (out: ServerCart) => {
      if (out.version < newest.current) return false // older than what's on screen
      newest.current = out.version
      queryClient.setQueryData(key, out)
      return true
    },
    [queryClient, key],
  )
  useEffect(() => {
    newest.current = -1 // a different customer (or none): start over
  }, [user?.id])

  const query = useQuery({
    queryKey: key,
    enabled: serverMode,
    queryFn: async () => {
      const out = unwrap(await api.GET('/api/v1/cart'))
      const shown = queryClient.getQueryData<ServerCart>(key)
      if (shown && out.version < newest.current) return shown
      newest.current = Math.max(newest.current, out.version)
      return out
    },
    // Coming back to the tab (after lunch, after two days) re-checks stock and prices.
    staleTime: 0,
    refetchOnWindowFocus: 'always',
    refetchOnReconnect: 'always',
  })

  const [error, setError] = useState<unknown>(null)
  const mutation = useMutation({
    mutationKey: ['cart-change'],
    scope: { id: 'cart' }, // one cart call at a time, in the order of the taps
    mutationFn: async (op: Op): Promise<ServerCart> => {
      // The line's id is looked up when the call RUNS, not when you tapped: a
      // dish added a moment ago only gets its real id once that add returns.
      const lineId = async (menuItemId: string) => {
        const shown = queryClient.getQueryData<ServerCart>(key)
        let id = shown?.items.find((i) => i.menu_item_id === menuItemId)?.id
        if (!id || id.startsWith('pending-')) {
          const fresh = unwrap(await api.GET('/api/v1/cart'))
          id = fresh.items.find((i) => i.menu_item_id === menuItemId)?.id
        }
        return id
      }
      switch (op.kind) {
        case 'add':
          return unwrap(
            await api.POST('/api/v1/cart/items', { body: { menu_item_id: op.menuItemId, quantity: 1, replace_restaurant: op.replace } }),
          )
        case 'set': {
          const id = await lineId(op.menuItemId)
          if (!id) return unwrap(await api.GET('/api/v1/cart'))
          if (op.qty <= 0) return unwrap(await api.DELETE('/api/v1/cart/items/{item_id}', { params: { path: { item_id: id } } }))
          return unwrap(await api.PATCH('/api/v1/cart/items/{item_id}', { params: { path: { item_id: id } }, body: { quantity: op.qty } }))
        }
        case 'removeLine': {
          const id = await lineId(op.menuItemId)
          if (!id) return unwrap(await api.GET('/api/v1/cart'))
          return unwrap(await api.DELETE('/api/v1/cart/items/{item_id}', { params: { path: { item_id: id } } }))
        }
        case 'clear':
          return unwrap(await api.DELETE('/api/v1/cart'))
        case 'acknowledge':
          return unwrap(await api.POST('/api/v1/cart/validate', { body: { acknowledge_prices: true } }))
      }
    },
    onSuccess: (out) => {
      // Show the server's cart once the LAST queued tap is answered (this one
      // still counts as running while its onSuccess runs).
      if (queryClient.isMutating({ mutationKey: ['cart-change'] }) <= 1) accept(out)
      else newest.current = Math.max(newest.current, out.version)
    },
    onError: (e) => {
      setError(e)
      // The tap was refused: show the cart as the server really has it.
      void queryClient.invalidateQueries({ queryKey: key })
    },
  })

  const serverState = useMemo(() => (query.data ? fromServer(query.data) : EMPTY), [query.data])
  const cart = serverMode ? serverState : guest

  const dispatch = useCallback(
    (action: CartAction) => {
      if (!serverMode) return guestDispatch(action)
      setError(null)
      const shown = queryClient.getQueryData<ServerCart>(key)
      const shownState = shown ? fromServer(shown) : EMPTY
      const line = 'menuItemId' in action ? shownState.lines.find((l) => l.menuItemId === action.menuItemId) : undefined
      let op: Op | null = null
      switch (action.type) {
        case 'add':
          op = { kind: 'add', menuItemId: action.item.menuItemId, replace: isOtherRestaurant(shownState, action.restaurant.id) }
          break
        case 'remove':
          if (line) op = { kind: 'set', menuItemId: action.menuItemId, qty: line.qty - 1 }
          break
        case 'setQty':
          if (line) op = { kind: 'set', menuItemId: action.menuItemId, qty: action.qty }
          break
        case 'removeLine':
          if (line) op = { kind: 'removeLine', menuItemId: action.menuItemId }
          break
        case 'clear':
          op = { kind: 'clear' }
          break
      }
      if (!op) return
      // Synchronously, so a second tap in the same instant builds on this one.
      void queryClient.cancelQueries({ queryKey: key })
      queryClient.setQueryData(key, optimistic(shown, action))
      mutation.mutate(op)
    },
    [serverMode, queryClient, key, mutation],
  )

  // ---------- logging in with a guest cart ----------
  const [conflict, setConflict] = useState<{ saved: string; guest: string } | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const merging = useRef(false)

  const runMerge = useCallback(
    async (onConflict: 'ask' | 'keep_saved' | 'use_guest') => {
      if (!guest.restaurant || guest.lines.length === 0) return
      const result = await api.POST('/api/v1/cart/merge', {
        body: {
          restaurant_id: guest.restaurant.id,
          // Ids and quantities only: the server looks up names and prices itself.
          items: guest.lines.map((l) => ({ menu_item_id: l.menuItemId, quantity: Math.min(MAX_QTY, l.qty) })),
          on_conflict: onConflict,
        },
      })
      if (!result.data) return // keep the guest cart and try again next time
      const out = result.data
      if (out.conflict) {
        setConflict({ saved: out.saved_restaurant ?? 'another restaurant', guest: out.guest_restaurant ?? 'this restaurant' })
        return
      }
      setConflict(null)
      guestDispatch({ type: 'clear' }) // only now: the server has it
      accept(out.cart)
      const parts: string[] = []
      if (onConflict === 'keep_saved') parts.push(`Kept your saved cart from ${out.saved_restaurant}.`)
      else if (onConflict === 'use_guest') parts.push(`Your cart now has the dishes you picked at ${out.guest_restaurant}.`)
      else parts.push('The dishes you picked before logging in are in your cart now.')
      const { combined = [], capped = [], skipped = [] } = out
      if (combined.length) parts.push(`Added up: ${combined.join(', ')}.`)
      if (capped.length) parts.push(`At most ${MAX_QTY} of one dish: ${capped.join(', ')}.`)
      if (skipped.length) parts.push(`Left out: ${skipped.join('; ')}.`)
      setNotice(parts.join(' '))
    },
    [guest, accept],
  )

  useEffect(() => {
    if (!serverMode || guest.lines.length === 0 || merging.current || conflict) return
    merging.current = true
    void runMerge('ask').finally(() => {
      merging.current = false
    })
  }, [serverMode, guest.lines.length, conflict, runMerge])

  const value = useMemo<CartApi>(
    () => ({
      cart,
      dispatch,
      mode: serverMode ? 'server' : 'guest',
      // Also while the login is still being checked: until we know who you are,
      // we don't know which cart to show (a refresh on /checkout must not
      // flash the empty guest cart).
      loading: (loggedIn && !user) || (serverMode && query.isPending),
      error: error ?? (serverMode ? query.error : null),
      clearError: () => setError(null),
      revalidate: async () => {
        if (!serverMode) return
        try {
          accept(unwrap(await api.POST('/api/v1/cart/validate', { body: { acknowledge_prices: false } })))
        } catch (e) {
          setError(e)
        }
      },
      acknowledgePrices: () => {
        if (serverMode) mutation.mutate({ kind: 'acknowledge' })
      },
      notice,
      dismissNotice: () => setNotice(null),
    }),
    [cart, dispatch, serverMode, loggedIn, user, query.isPending, query.error, error, accept, mutation, notice],
  )

  return (
    <Ctx.Provider value={value}>
      {children}
      <MergeCartDialog
        open={conflict !== null}
        saved={conflict?.saved ?? ''}
        guest={conflict?.guest ?? ''}
        onKeepSaved={() => void runMerge('keep_saved')}
        onUseGuest={() => void runMerge('use_guest')}
      />
    </Ctx.Provider>
  )
}

export function useCart(): CartApi {
  const ctx = useContext(Ctx)
  if (!ctx) throw new Error('useCart must be used inside <CartProvider>')
  return ctx
}
