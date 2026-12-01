import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { fakeApi, renderAt } from '../test/render'
import { RiderReviewForm } from './RiderReviewForm'

const CUSTOMER = { id: 'c1', name: 'Arushi Sharma', email: 'a@x.dev', role: 'CUSTOMER' }
const form = <RiderReviewForm orderId="o1" riderName="Bilal Khan" />

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  sessionStorage.setItem('qs.token', 'test-token')
})

describe('rating the rider', () => {
  it('rates the rider by first name, separately from the food', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/orders/o1/rider-review' && request.method === 'POST')
        return { status: 201, body: { id: 'v1', order_id: 'o1', rating: 4, comment: 'Quick', problem_category: null, created_at: '2026-12-01T05:00:00Z' } }
      return undefined // GET: 404, not rated yet
    })
    renderAt('/o', [{ path: '/o', element: form }])
    expect(await screen.findByRole('heading', { name: 'How was Bilal, your rider?' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Rate rider' })).toBeDisabled()
    await userEvent.click(screen.getByRole('radio', { name: /4 stars/ }))
    await userEvent.type(screen.getByLabelText('Comment about the rider'), 'Quick')
    await userEvent.click(screen.getByRole('button', { name: 'Rate rider' }))
    expect(api.calls.find((c) => c.method === 'POST')?.body).toEqual({ rating: 4, comment: 'Quick', problem: null })
    expect(await screen.findByText('Thanks for rating Bilal!')).toBeInTheDocument()
  })

  it('reports a problem only with a category chosen', async () => {
    const api = fakeApi((url, request) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/orders/o1/rider-review' && request.method === 'POST')
        return { status: 201, body: { id: 'v1', order_id: 'o1', rating: 1, comment: '', problem_category: 'FOOD_DAMAGED', created_at: '2026-12-01T05:00:00Z' } }
      return undefined
    })
    renderAt('/o', [{ path: '/o', element: form }])
    await userEvent.click(await screen.findByRole('radio', { name: /^★?1 star$/ }))
    await userEvent.click(screen.getByLabelText('Report a problem with the delivery'))
    const submit = screen.getByRole('button', { name: 'Rate and report' })
    expect(submit).toBeDisabled()
    await userEvent.selectOptions(screen.getByLabelText('What went wrong?'), 'FOOD_DAMAGED')
    await userEvent.type(screen.getByLabelText('Details'), 'Dal spilled in the bag')
    await userEvent.click(submit)
    expect(api.calls.find((c) => c.method === 'POST')?.body).toEqual({
      rating: 1,
      comment: '',
      problem: { category: 'FOOD_DAMAGED', details: 'Dal spilled in the bag' },
    })
    expect(await screen.findByText(/QuickServe will look into the problem you reported/)).toBeInTheDocument()
  })

  it('says thanks instead of the form once rated', async () => {
    fakeApi((url) => {
      if (url.pathname === '/api/v1/users/me') return { body: CUSTOMER }
      if (url.pathname === '/api/v1/orders/o1/rider-review')
        return { body: { id: 'v1', order_id: 'o1', rating: 5, comment: '', problem_category: null, created_at: '2026-12-01T05:00:00Z' } }
      return undefined
    })
    renderAt('/o', [{ path: '/o', element: form }])
    expect(await screen.findByText('Thanks for rating Bilal!')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Rate rider' })).not.toBeInTheDocument()
  })
})
