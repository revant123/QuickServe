import { act, render, screen } from '@testing-library/react'
import { fetchAwake, wakeTiming } from '../api/wake'
import { WakingNotice } from './WakingNotice'

const saved = { ...wakeTiming }
afterEach(() => {
  Object.assign(wakeTiming, saved)
  vi.unstubAllGlobals()
})

it('shows while the API wakes up, then goes away', async () => {
  Object.assign(wakeTiming, { firstDelayMs: 20, maxDelayMs: 20, deadlineMs: 500 })
  let awake = false
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input instanceof Request ? input.url : String(input))
      if (url.pathname === '/health')
        return awake ? new Response('{}', { headers: { 'Content-Type': 'application/json' } }) : new Response('', { status: 429 })
      return awake
        ? new Response('[]', { headers: { 'Content-Type': 'application/json' } })
        : new Response('Too Many Requests', { status: 429 })
    }),
  )
  render(<WakingNotice />)
  expect(screen.queryByRole('status')).not.toBeInTheDocument()

  let done!: Promise<Response>
  act(() => {
    done = fetchAwake(new Request('http://localhost/api/v1/restaurants'))
  })
  expect(await screen.findByRole('status')).toHaveTextContent(/kitchen is waking up/i)

  awake = true
  await act(async () => {
    await done
  })
  expect(screen.queryByRole('status')).not.toBeInTheDocument()
})
