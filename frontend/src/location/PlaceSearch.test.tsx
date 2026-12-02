import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { LocationPicker } from '../components/LocationPicker'
import { fakeApi, renderAt } from '../test/render'

beforeEach(() => localStorage.clear())

describe('Deliver to: any Indian pincode or area', () => {
  it('offers the cities with stores, finds a pincode, and delivers there', async () => {
    const api = fakeApi((url) => {
      if (url.pathname === '/api/v1/locations/cities')
        return {
          body: [
            { city: 'Bengaluru', state: 'Karnataka', stores: 5, latitude: '12.950000', longitude: '77.610000', pincode: '560011' },
            { city: 'Leh', state: 'Ladakh', stores: 1, latitude: '34.164200', longitude: '77.584800', pincode: '194101' },
          ],
        }
      if (url.pathname === '/api/v1/locations/search')
        return {
          body: [
            { pincode: '560034', area: 'Koramangala I Block', district: 'Bengaluru Urban', state: 'Karnataka', latitude: '12.935200', longitude: '77.624500', approximate: false, label: 'x' },
            { pincode: '560095', area: 'Koramangala VI Bk', district: 'Bengaluru Urban', state: 'Karnataka', latitude: '12.940000', longitude: '77.620000', approximate: true, label: 'y' },
          ],
        }
      return undefined
    })
    renderAt('/', [{ path: '/', element: <LocationPicker /> }])
    expect(api.calls.some((c) => c.path.includes('/locations/'))).toBe(false) // nothing fetched until opened
    await userEvent.click(screen.getByRole('button', { name: /Deliver to/ }))
    expect(await screen.findByRole('button', { name: /Leh/ })).toBeInTheDocument()

    await userEvent.type(screen.getByLabelText('Pincode or area'), 'koramangala')
    expect(await screen.findByText(/approximate location/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /560034 Koramangala I Block/ }))
    expect(screen.getByRole('button', { name: /Deliver to/ })).toHaveTextContent('Koramangala I Block, Bengaluru Urban 560034')
    expect(JSON.parse(localStorage.getItem('qs.place') ?? '{}')).toEqual({ lat: 12.9352, lng: 77.6245, label: 'Koramangala I Block, Bengaluru Urban 560034' })
    expect(api.calls.some((c) => c.path.includes('q=koramangala'))).toBe(true)
  })
})
