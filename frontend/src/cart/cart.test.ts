import { serverCart } from '../test/cartFixtures'
import { cartReducer, EMPTY, estimatedItemTotal, fromServer, isOtherRestaurant, itemCount, MAX_QTY, orderable, type CartRestaurant, type CartState } from './cart'

const dhaba: CartRestaurant = { id: 'r1', name: 'Pal Dhaba', region: 'north' }
const dosa: CartRestaurant = { id: 'r2', name: 'Dosa Junction', region: 'south' }
const naan = { menuItemId: 'm1', name: 'Butter Naan', price: '50.00', isVeg: true }
const dal = { menuItemId: 'm2', name: 'Dal Makhani', price: '240.00', isVeg: true }

const add = (s: CartState, restaurant = dhaba, item = naan) => cartReducer(s, { type: 'add', restaurant, item })

describe('cart', () => {
  it('adds a dish, then increases its quantity', () => {
    const s = add(add(EMPTY))
    expect(s.lines).toEqual([{ ...naan, qty: 2 }])
    expect(itemCount(s)).toBe(2)
  })

  it('caps the quantity of one dish', () => {
    let s = EMPTY
    for (let i = 0; i < MAX_QTY + 5; i++) s = add(s)
    expect(s.lines[0]!.qty).toBe(MAX_QTY)
  })

  it('removing the last unit empties the cart and forgets the restaurant', () => {
    const s = cartReducer(add(EMPTY), { type: 'remove', menuItemId: 'm1' })
    expect(s).toEqual(EMPTY)
  })

  it('a dish from another restaurant starts a new cart (the screen asks first)', () => {
    const s = add(add(EMPTY), dhaba, dal)
    expect(isOtherRestaurant(s, 'r2')).toBe(true)
    const next = add(s, dosa, { menuItemId: 'm9', name: 'Masala Dosa', price: '150.00', isVeg: true })
    expect(next.restaurant).toEqual(dosa)
    expect(next.lines.map((l) => l.name)).toEqual(['Masala Dosa'])
  })

  it('estimates the item total in whole paise, without float drift', () => {
    let s = add(EMPTY, dhaba, { ...naan, price: '0.10' })
    s = add(s, dhaba, { ...dal, price: '0.20' })
    expect(estimatedItemTotal(s)).toBe('0.30') // 0.1 + 0.2 in floats is 0.30000000000000004
  })

  it('sets a quantity within 1 to MAX_QTY, and removes a whole line', () => {
    const s = add(add(EMPTY), dhaba, dal)
    expect(cartReducer(s, { type: 'setQty', menuItemId: 'm1', qty: 99 }).lines[0]!.qty).toBe(MAX_QTY)
    expect(cartReducer(s, { type: 'setQty', menuItemId: 'm1', qty: 0 }).lines.map((l) => l.name)).toEqual(['Dal Makhani'])
    expect(cartReducer(cartReducer(s, { type: 'removeLine', menuItemId: 'm1' }), { type: 'removeLine', menuItemId: 'm2' })).toEqual(EMPTY)
  })

  it('reads the server cart, and leaves unorderable lines out of the total', () => {
    const s = fromServer(
      serverCart([
        { menu_item_id: 'm1', name: 'Butter Naan', quantity: 2, unit_price: '50.00' },
        { menu_item_id: 'm2', name: 'Dal Makhani', quantity: 1, unit_price: '240.00', status: 'OUT_OF_STOCK', available: 0 },
      ]),
    )
    expect(s.restaurant).toMatchObject({ id: 'r1', region: 'north', isOpen: true }) // region from the cuisines
    expect(s.lines.map((l) => [l.name, l.lineId, orderable(l)])).toEqual([
      ['Butter Naan', 'line-1', true],
      ['Dal Makhani', 'line-2', false],
    ])
    expect(itemCount(s)).toBe(3) // the badge still counts the sold-out dish
    expect(estimatedItemTotal(s)).toBe('100.00')
    expect(s.server).toMatchObject({ version: 1, canCheckout: false })
  })
})
