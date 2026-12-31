import { useSyncExternalStore } from 'react'
import { isWaking, subscribeWaking } from '../api/wake'

/**
 * Shown while the API wakes up (see api/wake.ts), so a slow first request
 * looks like waiting, not like a broken app.
 */
export function WakingNotice() {
  const waking = useSyncExternalStore(subscribeWaking, isWaking, () => false)
  if (!waking) return null
  return (
    <div className="waking-notice" role="status" aria-live="polite">
      <span className="spinner" aria-hidden="true" />
      <span>
        <strong>Our kitchen is waking up.</strong> The server sleeps when nobody is ordering, so the first visit takes
        about a minute. Your page will load by itself.
      </span>
    </div>
  )
}
