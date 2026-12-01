import { useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { api, unwrap } from '../api/client'
import { ErrorBox } from '../components/ui'
import { useAuth } from './AuthProvider'

/**
 * Shown instead of everything else while an account still has the one-time
 * password an admin gave it. The server enforces the same rule (every other
 * request answers 403), so this screen is the friendly half of it.
 */
export function ChangePasswordScreen() {
  const { user, logout } = useAuth()
  const queryClient = useQueryClient()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [again, setAgain] = useState('')
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)
  const mismatch = again.length > 0 && next !== again

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      unwrap(await api.POST('/api/v1/auth/change-password', { body: { current_password: current, new_password: next } }))
      await queryClient.invalidateQueries({ queryKey: ['me'] })
    } catch (err) {
      setError(err)
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="stack auth">
      <form className="panel panel-body form" onSubmit={submit}>
        <h1 className="section-title">Choose your password</h1>
        <p className="small">
          Welcome{user ? `, ${user.name}` : ''}. Your account was set up with a one-time password. Pick your own before you continue; nobody at QuickServe will know it.
        </p>
        <label htmlFor="pw-current">One-time password</label>
        <input id="pw-current" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} required />
        <label htmlFor="pw-new">New password (at least 8 characters)</label>
        <input id="pw-new" type="password" autoComplete="new-password" minLength={8} value={next} onChange={(e) => setNext(e.target.value)} required />
        <label htmlFor="pw-again">New password again</label>
        <input id="pw-again" type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} required />
        {mismatch && (
          <p className="form-error" role="alert">
            The two new passwords don't match.
          </p>
        )}
        {error !== null && <ErrorBox error={error} />}
        <button type="submit" className="btn" disabled={busy || !current || next.length < 8 || next !== again}>
          {busy ? 'Saving…' : 'Save and continue'}
        </button>
        <button type="button" className="link-btn small" onClick={() => void logout()}>
          Log out
        </button>
      </form>
    </main>
  )
}
