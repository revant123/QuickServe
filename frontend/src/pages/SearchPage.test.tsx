import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../test/render'
import { SearchPage } from './SearchPage'

const hyderabad = {
  city: 'Hyderabad', restaurant_id: 'r9', restaurant: 'Paradise', dish: 'Hyderabadi Dum Biryani', price: '350.00',
  matches: 6, latitude: '17.4065', longitude: '78.4772',
} // prettier-ignore

describe('Search', () => {
  beforeEach(() => localStorage.clear())

  it('when nothing near matches, offers the cities that have the dish and can switch to one', async () => {
    const { calls } = fakeApi((url) => {
      if (url.pathname !== '/api/v1/search') return undefined
      const nearHyderabad = url.searchParams.get('lat') === '17.4065'
      return {
        body: nearHyderabad
          ? {
              query: 'biryani',
              matched: 'exact',
              restaurants: [],
              dishes: [],
              elsewhere: [],
            }
          : {
              query: 'biryani',
              matched: 'none',
              restaurants: [],
              dishes: [],
              elsewhere: [hyderabad],
            },
      }
    })
    renderAt('/search?q=biryani', [{ path: '/search', element: <SearchPage /> }])

    expect(await screen.findByRole('heading', { name: 'Available in other cities' })).toBeInTheDocument()
    expect(screen.getByText(/Nothing that delivers to Sector 22, Chandigarh matches "biryani"/)).toBeInTheDocument()
    expect(screen.getByText(/Hyderabadi Dum Biryani at Paradise/)).toHaveTextContent('6 dishes')

    await userEvent.click(screen.getByRole('button', { name: 'Deliver to Hyderabad' }))
    expect(await screen.findByText('Delivering to Hyderabad')).toBeInTheDocument()
    expect(calls.at(-1)?.path).toContain('lat=17.4065')
    expect(JSON.parse(localStorage.getItem('qs.place')!)).toMatchObject({
      label: 'Hyderabad',
      lat: 17.4065,
    })
  })

  it('copes with a server that does not send `elsewhere` yet', async () => {
    fakeApi((url) =>
      url.pathname === '/api/v1/search'
        ? {
            body: {
              query: 'pizza',
              matched: 'none',
              restaurants: [],
              dishes: [],
            },
          }
        : undefined,
    )
    renderAt('/search?q=pizza', [{ path: '/search', element: <SearchPage /> }])
    expect(await screen.findByText(/Try another dish or a cuisine/)).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /other cities/ })).not.toBeInTheDocument()
  })
})
