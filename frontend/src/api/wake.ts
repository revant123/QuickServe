/**
 * Waking the API when Render's free plan has put it to sleep.
 *
 * A Free web service on Render spins down after 15 minutes with no requests,
 * and the next request starts it again, which takes about a minute (Render
 * docs, "Deploy for Free"). While it starts, the request can come back from
 * Render's front door instead of from QuickServe: a 429 or 503 with no JSON
 * body. QuickServe's own errors always carry JSON ({"detail": ...}), so the
 * missing JSON is how this file tells "asleep" apart from a real answer.
 *
 * What happens then:
 *   1. One wake-up runs for the whole page, however many requests failed.
 *      It knocks on Render directly (VITE_WAKE_URL, set in vercel.json), then
 *      asks our own /health until it answers, for up to two minutes.
 *   2. A GET or HEAD is sent again. RFC 9110 calls them safe: repeating one
 *      changes nothing on the server.
 *   3. A POST, PUT, PATCH or DELETE is sent again only after a 429 from the
 *      front door, which means the request never reached QuickServe. After a
 *      502, 503 or 504, or a network error, it might have run, so it is never
 *      repeated: the screen shows the error and the person can try again.
 */

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])
const ASLEEP_STATUSES = new Set([429, 502, 503, 504])

/** Timings, exported so tests can make them short. */
export const wakeTiming = { firstDelayMs: 1500, maxDelayMs: 8000, deadlineMs: 120_000 }

const WAKE_URL: string = import.meta.env.VITE_WAKE_URL ?? ''

// --- "is the API waking up?" for the notice on screen ---

let waking = false
const listeners = new Set<() => void>()

export function isWaking(): boolean {
  return waking
}

export function subscribeWaking(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

function setWaking(value: boolean) {
  if (waking === value) return
  waking = value
  listeners.forEach((listener) => listener())
}

// --- telling "asleep" from a real answer ---

/** True when the reply came from Render's or Vercel's front door, not from QuickServe. */
export function isAsleepResponse(response: Response): boolean {
  if (!ASLEEP_STATUSES.has(response.status)) return false
  const type = response.headers.get('Content-Type') ?? ''
  return !type.includes('application/json')
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

/**
 * Knock on Render directly. Vercel forwards every visitor from a few shared
 * addresses, and Render may turn those away while the service starts.
 * mode "no-cors": the knock only has to arrive; its reply isn't read.
 */
export function knock(): void {
  if (!WAKE_URL) return
  globalThis.fetch(WAKE_URL, { mode: 'no-cors', cache: 'no-store' }).catch(() => undefined)
}

let wakeUp: Promise<boolean> | null = null

/** Wake the API. Resolves true once /health answers, false after the deadline. */
export function wakeApi(): Promise<boolean> {
  if (wakeUp) return wakeUp
  setWaking(true)
  wakeUp = (async () => {
    knock()
    const started = Date.now()
    let delay = wakeTiming.firstDelayMs
    let lastKnock = started
    while (Date.now() - started < wakeTiming.deadlineMs) {
      await sleep(delay)
      try {
        const health = await globalThis.fetch(new URL('/health', window.location.origin), { cache: 'no-store' })
        if (health.ok) return true
      } catch {
        /* still starting: ask again */
      }
      if (Date.now() - lastKnock > 30_000) {
        knock()
        lastKnock = Date.now()
      }
      delay = Math.min(delay * 1.5, wakeTiming.maxDelayMs)
    }
    return false
  })().finally(() => {
    wakeUp = null
    setWaking(false)
  })
  return wakeUp
}

/** fetch for the API client: like fetch, but waits for a sleeping API to wake. */
export async function fetchAwake(request: Request): Promise<Response> {
  const safe = SAFE_METHODS.has(request.method.toUpperCase())
  const copy = request.clone() // a body can be read once; keep one for the retry
  let response: Response
  try {
    response = await globalThis.fetch(request)
  } catch (error) {
    // No reply at all. A safe request is repeated once the API is up; any
    // other one may have reached the server, so it is not.
    if (safe && (await wakeApi())) return globalThis.fetch(copy)
    if (!safe) void wakeApi()
    throw error
  }
  if (!isAsleepResponse(response)) return response
  const neverReachedUs = response.status === 429
  if (safe || neverReachedUs) {
    if (await wakeApi()) return globalThis.fetch(copy)
    return response
  }
  void wakeApi() // so the person's next tap works
  return response
}
