import { api, unwrap } from './client'
import { fetchAwake, isAsleepResponse, isWaking, subscribeWaking, wakeTiming } from './wake'

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const asleep = (status = 429) => new Response('Too Many Requests', { status, headers: { 'Content-Type': 'text/plain' } })

/** A fake network: answers the API with the given replies in order, and /health with `healthy()`. */
function network(replies: Response[], healthy: () => boolean = () => true) {
  const seen: { method: string; path: string; body: string }[] = []
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const request = input instanceof Request ? input : new Request(input)
    const path = new URL(request.url).pathname
    seen.push({ method: request.method, path, body: request.method === 'GET' ? '' : await request.clone().text() })
    if (path === '/health') return healthy() ? json(200, { status: 'ok' }) : asleep()
    return replies.shift() ?? json(404, { detail: 'Not found' })
  })
  vi.stubGlobal('fetch', fetchMock)
  return { seen, api: () => seen.filter((s) => s.path !== '/health') }
}

const saved = { ...wakeTiming }
beforeEach(() => Object.assign(wakeTiming, { firstDelayMs: 1, maxDelayMs: 2, deadlineMs: 200 }))
afterEach(() => {
  Object.assign(wakeTiming, saved)
  vi.unstubAllGlobals()
})

describe('telling a sleeping API from a real answer', () => {
  it.each([
    [asleep(429), true],
    [asleep(503), true],
    [asleep(504), true],
    [json(429, { detail: 'Too many login attempts' }), false], // our own rate limit: has JSON
    [json(503, { detail: 'Database unavailable' }), false],
    [asleep(500), false],
    [json(200, {}), false],
  ])('%#', (response, expected) => {
    expect(isAsleepResponse(response)).toBe(expected)
  })
})

describe('fetchAwake', () => {
  it('waits for the API to wake, then sends a GET again', async () => {
    const net = network([asleep(), json(200, [{ id: 1 }])])
    const response = await fetchAwake(new Request('http://localhost/api/v1/restaurants'))
    expect(response.status).toBe(200)
    expect(net.api()).toHaveLength(2)
    expect(net.seen.some((s) => s.path === '/health')).toBe(true)
  })

  it("sends a POST again after a 429 from Render's door: it never reached the API", async () => {
    const net = network([asleep(429), json(201, { id: 'o1' })])
    const response = await fetchAwake(
      new Request('http://localhost/api/v1/orders', { method: 'POST', body: '{"items":[1]}' }),
    )
    expect(response.status).toBe(201)
    expect(net.api().map((s) => s.body)).toEqual(['{"items":[1]}', '{"items":[1]}'])
  })

  it('never repeats a POST after a 502, 503 or 504: it may already have run', async () => {
    const net = network([asleep(504), json(201, { id: 'o1' })])
    const response = await fetchAwake(new Request('http://localhost/api/v1/orders', { method: 'POST', body: '{}' }))
    expect(response.status).toBe(504)
    expect(net.api()).toHaveLength(1)
  })

  it("leaves QuickServe's own 429 alone (it has a reason to show)", async () => {
    const net = network([json(429, { detail: 'Too many login attempts. Try again in a minute.' })])
    const response = await fetchAwake(new Request('http://localhost/api/v1/auth/login', { method: 'POST', body: '{}' }))
    expect(response.status).toBe(429)
    expect(net.seen).toHaveLength(1)
  })

  it('gives up after the deadline and returns the original reply', async () => {
    network([asleep()], () => false)
    const response = await fetchAwake(new Request('http://localhost/api/v1/restaurants'))
    expect(response.status).toBe(429)
  })

  it('wakes the API once, however many requests were waiting', async () => {
    let healthChecks = 0
    const net = network([asleep(), asleep(), json(200, []), json(200, [])], () => ++healthChecks > 2)
    const [a, b] = await Promise.all([
      fetchAwake(new Request('http://localhost/api/v1/a')),
      fetchAwake(new Request('http://localhost/api/v1/b')),
    ])
    expect([a.status, b.status]).toEqual([200, 200])
    expect(net.seen.filter((s) => s.path === '/health')).toHaveLength(3)
  })

  it('tells the notice when waking starts and ends', async () => {
    network([asleep(), json(200, [])])
    const changes: boolean[] = []
    const stop = subscribeWaking(() => changes.push(isWaking()))
    await fetchAwake(new Request('http://localhost/api/v1/restaurants'))
    stop()
    expect(changes).toEqual([true, false])
  })
})

describe('what the person reads if waking takes too long', () => {
  it('says the server is waking, not "Request failed (429)"', async () => {
    network([asleep()], () => false)
    const error = await api.GET('/api/v1/pricing').then(unwrap).catch((e: unknown) => e)
    expect((error as Error).message).toMatch(/waking up/)
  })
})
