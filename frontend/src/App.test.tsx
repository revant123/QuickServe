import { bottomNavVisible } from './App'

describe('bottom tabs on a phone', () => {
  it('hide wherever a bottom bar needs the space: menu, cart and checkout ("Place order")', () => {
    expect(bottomNavVisible('/r/abc', false)).toBe(false)
    expect(bottomNavVisible('/cart', false)).toBe(false)
    expect(bottomNavVisible('/checkout', false)).toBe(false)
  })

  it('show everywhere else', () => {
    for (const path of ['/', '/search', '/orders', '/orders/123', '/profile']) expect(bottomNavVisible(path, false)).toBe(true)
  })

  it('always show on a desktop, where they are a side rail', () => {
    expect(bottomNavVisible('/checkout', true)).toBe(true)
  })
})
