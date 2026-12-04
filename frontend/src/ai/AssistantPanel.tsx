import { useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { useAuth } from '../auth/AuthProvider'
import { answerConfirmation, sendMessage, useAiStatus, type Action, type AssistantId, type ChatOut, type Pending, type Place } from './api'

type Turn =
  | { who: 'user'; text: string }
  | { who: 'assistant'; text: string; actions: Action[]; pending: Pending[] }
  | { who: 'error'; text: string }

const STATUS_WORD: Record<string, string> = {
  ok: 'done',
  not_found: 'not found',
  not_allowed: 'not allowed',
  invalid_arguments: 'retrying',
  rejected: 'not possible',
  timeout: 'too slow',
  error: 'failed',
}

/**
 * A chat with one of QuickServe's assistants, in a sheet over the page.
 *
 * What the assistant did is shown, not just what it said: each answer lists
 * the tools it used ("Checked the order: done"). Actions that change
 * something (adding to the cart, cancelling) show a card the customer must
 * confirm; the sentence on it is written by the server from real data, never
 * by the model.
 */
export function AssistantPanel({
  assistant,
  title,
  intro,
  starters = [],
  place,
  orderId,
  buttonLabel,
  buttonClass = 'btn',
}: {
  assistant: AssistantId
  title: string
  intro: string
  starters?: string[]
  place?: Place
  orderId?: string
  buttonLabel: string
  buttonClass?: string
}) {
  const { user } = useAuth()
  const [open, setOpen] = useState(false)
  const status = useAiStatus(open && !!user)
  const [turns, setTurns] = useState<Turn[]>([])
  const [conversationId, setConversationId] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState('')
  const dialog = useRef<HTMLDialogElement>(null)
  const end = useRef<HTMLDivElement>(null)
  const queryClient = useQueryClient()

  useEffect(() => {
    const d = dialog.current
    if (!d) return
    if (open && !d.open) d.showModal?.()
    if (!open && d.open) d.close()
  }, [open])
  useEffect(() => {
    // Braces matter: Chrome's scrollIntoView now returns a Promise, and an effect
    // that returns anything but a function crashes React on the next update.
    void end.current?.scrollIntoView?.({ block: 'end' })
  }, [turns, busy])

  const available = status.data?.assistants.some((a) => a.id === assistant)
  const ready = !!user && status.data?.configured && available

  function received(out: ChatOut) {
    setConversationId(out.conversation_id)
    setTurns((t) => [...t, { who: 'assistant', text: out.answer, actions: out.actions, pending: out.pending ?? [] }])
    // The assistant may have changed the cart or an order: refresh what the app shows.
    if (out.actions.some((a) => a.status === 'ok' && a.tool === 'add_to_cart')) queryClient.invalidateQueries({ queryKey: ['cart'] })
    if (out.actions.some((a) => a.status === 'ok' && a.tool.startsWith('request_'))) {
      queryClient.invalidateQueries({ queryKey: ['orders'] })
      queryClient.invalidateQueries({ queryKey: ['order'] })
    }
  }

  async function run(job: () => Promise<ChatOut>) {
    setBusy(true)
    try {
      received(await job())
    } catch (e) {
      const text = e instanceof ApiError ? e.message : 'Something went wrong. Please try again.'
      setTurns((t) => [...t, { who: 'error', text }])
    } finally {
      setBusy(false)
    }
  }

  function send(message: string) {
    const text = message.trim()
    if (!text || busy) return
    setDraft('')
    // A new message replaces any unanswered confirmation (the server expires it too).
    setTurns((t) => [...t.map((x) => (x.who === 'assistant' ? { ...x, pending: [] } : x)), { who: 'user', text }])
    void run(() => sendMessage({ message: text, assistant, conversation_id: conversationId, place, order_id: orderId }))
  }

  function answer(p: Pending, approve: boolean) {
    setTurns((t) => [
      ...t.map((x) => (x.who === 'assistant' ? { ...x, pending: x.pending.filter((y) => y.id !== p.id) } : x)),
      { who: 'user', text: approve ? 'Yes, go ahead' : 'No thanks' },
    ])
    void run(() => answerConfirmation(p.id, approve))
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    send(draft)
  }

  return (
    <>
      <button type="button" className={buttonClass} onClick={() => setOpen(true)}>
        {buttonLabel}
      </button>
      <dialog ref={dialog} className="sheet assistant" aria-labelledby={`ai-${assistant}-title`} onCancel={() => setOpen(false)} onClose={() => setOpen(false)}>
        <div className="assistant-head">
          <h2 id={`ai-${assistant}-title`}>{title}</h2>
          <button type="button" className="icon-btn" aria-label="Close" onClick={() => setOpen(false)}>
            ✕
          </button>
        </div>
        {!user ? (
          <p className="notice">
            <Link to="/login">Log in</Link> to use the assistant.
          </p>
        ) : status.isPending ? (
          <p className="muted small">Checking the assistant…</p>
        ) : status.isError ? (
          <p className="notice">Couldn't reach the assistant. Please try again.</p>
        ) : !status.data.configured ? (
          <p className="notice">The AI assistant isn't set up yet. Everything else in QuickServe works as usual.</p>
        ) : !available ? (
          <p className="notice">This assistant isn't available for your account.</p>
        ) : (
          <>
            <div className="assistant-log" aria-live="polite">
              {turns.length === 0 && (
                <div className="assistant-intro">
                  <p className="muted small">{intro}</p>
                  {starters.length > 0 && (
                    <div className="chips" role="group" aria-label="Try asking">
                      {starters.map((s) => (
                        <button key={s} type="button" className="chip" onClick={() => send(s)}>
                          {s}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}
              {turns.map((t, i) =>
                t.who === 'user' ? (
                  <p key={i} className="bubble me">
                    {t.text}
                  </p>
                ) : t.who === 'error' ? (
                  <p key={i} className="bubble error" role="alert">
                    {t.text}
                  </p>
                ) : (
                  <div key={i} className="bubble them">
                    {t.actions.length > 0 && (
                      <ul className="ai-actions" aria-label="What the assistant did">
                        {t.actions.map((a, j) => (
                          <li key={j} className={`ai-action ${a.status === 'ok' ? 'ok' : 'warn'}`}>
                            {a.label}: {STATUS_WORD[a.status] ?? a.status}
                          </li>
                        ))}
                      </ul>
                    )}
                    {t.pending.length === 0 && <p>{t.text}</p>}
                    {t.pending.map((p) => (
                      <div key={p.id} className="confirm-card" role="group" aria-label="Needs your confirmation">
                        <p className="eyebrow">Needs your OK</p>
                        <p>{p.summary}</p>
                        <div className="row">
                          <button type="button" className="btn small-btn" disabled={busy} onClick={() => answer(p, true)}>
                            Yes, go ahead
                          </button>
                          <button type="button" className="btn ghost small-btn" disabled={busy} onClick={() => answer(p, false)}>
                            No thanks
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                ),
              )}
              {busy && <p className="muted small">Thinking…</p>}
              <div ref={end} />
            </div>
            <form className="assistant-form" onSubmit={onSubmit}>
              <label htmlFor={`ai-${assistant}-input`} className="visually-hidden">
                Message
              </label>
              <input
                id={`ai-${assistant}-input`}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                maxLength={1000}
                placeholder="Type a message"
                autoComplete="off"
                disabled={!ready || busy}
              />
              <button type="submit" className="btn small-btn" disabled={!ready || busy || !draft.trim()}>
                Send
              </button>
            </form>
            <p className="muted tiny">AI can make mistakes. Prices and order details come from QuickServe; anything that changes your cart or order asks you first.</p>
          </>
        )}
      </dialog>
    </>
  )
}
