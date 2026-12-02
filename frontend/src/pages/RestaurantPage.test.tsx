import { screen, within } from '@testing-library/react'
import { fakeApi, renderAt } from '../test/render'
import { RestaurantPage } from './RestaurantPage'

const R = {
  id: 'r1', name: 'Koramangala Tiffin Room', address: 'Koramangala 5th Block, Bengaluru 560034', city: 'Bengaluru', pincode: '560034',
  is_open: true, packaging_charge: '10.00', latitude: '12.9352', longitude: '77.6245', delivery_radius_km: '7.0',
  cuisines: ['South Indian', 'Udupi'], avg_prep_minutes: 12, rating: null, rating_count: 0,
} // prettier-ignore
const dish = (id: string, name: string, category: string) => ({
  id, name, description: '', price: '120.00', is_veg: true, category, orderable: true, badge: null, units_left: null,
}) // prettier-ignore

describe('Menu page', () => {
  it('groups dishes by category, in menu order, with links to each section', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/restaurants/r1') return { body: R }
      if (url.pathname === '/api/v1/restaurants/r1/menu')
        return { body: [dish('a', 'Masala Dosa', 'Breakfast'), dish('b', 'Idli Vada', 'Breakfast'), dish('c', 'South Indian Meals', 'Thalis & Combos'), dish('d', 'Filter Coffee', 'Beverages')] }
      if (url.pathname === '/api/v1/restaurants/r1/reviews') return { body: { rating: null, rating_count: 0, stars: {}, reviews: [] } }
      return undefined
    })
    renderAt('/r/r1', [{ path: '/r/:id', element: <RestaurantPage /> }])
    const sections = await screen.findAllByRole('region')
    const titles = sections.map((s) => within(s).getAllByRole('heading')[0]!.textContent)
    expect(titles).toEqual(['Breakfast', 'Thalis & Combos', 'Beverages'])
    expect(within(sections[0]!).getByRole('heading', { name: 'Masala Dosa' })).toBeInTheDocument()
    const nav = screen.getByRole('navigation', { name: 'Menu sections' })
    expect(within(nav).getByRole('link', { name: /Thalis & Combos/ })).toHaveAttribute('href', '#cat-thalis-combos')
  })

  it('still shows the menu to a guest when dishes come without a category (an older server mid-deploy)', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/restaurants/r1') return { body: R }
      if (url.pathname === '/api/v1/restaurants/r1/menu') {
        const old: Partial<ReturnType<typeof dish>> = dish('a', 'Masala Dosa', 'Breakfast')
        delete old.category
        return { body: [old] }
      }
      if (url.pathname === '/api/v1/restaurants/r1/reviews') return { body: { rating: null, rating_count: 0, stars: {}, reviews: [] } }
      return undefined
    })
    renderAt('/r/r1', [{ path: '/r/:id', element: <RestaurantPage /> }])
    expect(await screen.findByRole('heading', { name: 'Masala Dosa' })).toBeInTheDocument()
    const sections = screen.getAllByRole('region')
    expect(sections.map((s) => within(s).getAllByRole('heading')[0]!.textContent)).toEqual(['Menu'])
  })
})
