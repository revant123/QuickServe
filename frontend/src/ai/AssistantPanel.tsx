import { lazy, Suspense, useEffect, useRef, useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { PALETTE } from '../components/motion/palette'
import { useAuth } from '../auth/AuthProvider'
import { answerConfirmation, sendMessage, useAiStatus, type Action, type AssistantId, type ChatOut, type Pending, type Place } from './api'

// Loaded only when the assistant is first busy, so it costs the home page nothing.
const ThinkingLoader = lazy(() => import('../components/motion/ThinkingLoader').then((m) => ({ default: m.ThinkingLoader })))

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
  storeId,
  buttonLabel,
  buttonClass = 'btn',
  footnote,
}: {
  assistant: AssistantId
  title: string
  intro: string
  starters?: string[]
  place?: Place
  orderId?: string
  storeId?: string
  buttonLabel: string
  buttonClass?: string
  footnote?: string
}) {
  const [open, setOpen] = useState(false)
  const dialog = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const d = dialog.current
    if (!d) return
    if (open && !d.open) d.showModal?.()
    if (!open && d.open) d.close()
  }, [open])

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
        <AssistantChat assistant={assistant} intro={intro} starters={starters} place={place} orderId={orderId} storeId={storeId} active={open} footnote={footnote} />
      </dialog>
    </>
  )
}

/** Tools whose success changes what other pages show. */
const RIDER_ACTIONS = new Set(['request_trip_reassignment', 'request_rider_suspension'])
const STORE_ACTIONS = new Set(['set_store_open', 'set_item_availability', 'request_kitchen_capacity'])
const BATCH_ACTIONS = new Set(['create_batch', 'dispatch_now'])

/**
 * The conversation itself: the log, the confirmation cards and the message box.
 * Used inside the sheet above, and on its own on the admin Assistant page.
 * `active` delays the status check until the chat is actually shown.
 */
export function AssistantChat({
  assistant,
  intro,
  starters = [],
  place,
  orderId,
  storeId,
  active = true,
  footnote = 'AI can make mistakes. Prices and order details come from QuickServe; anything that changes your cart or order asks you first.',
}: {
  assistant: AssistantId
  intro: string
  starters?: string[]
  place?: Place
  orderId?: string
  storeId?: string
  active?: boolean
  footnote?: string
}) {
  const { user } = useAuth()
  const status = useAiStatus(active && !!user)
  const [turns, setTurns] = useState<Turn[]>([])
  const [conversationId, setConversationId] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)
  const [draft, setDraft] = useState('')
  const end = useRef<HTMLDivElement>(null)
  const queryClient = useQueryClient()

  useEffect(() => {
    // Braces matter: Chrome's scrollIntoView now returns a Promise, and an effect
    // that returns anything but a function crashes React on the next update.
    void end.current?.scrollIntoView?.({ block: 'end' })
  }, [turns, busy])

  const available = status.data?.assistants.some((a) => a.id === assistant)
  const ready = !!user && status.data?.configured && available
  const [showSuggestions, setShowSuggestions] = useState(false)
  // Questions this assistant answers well for this role, minus the page's own starters.
  const suggestions = (status.data?.assistants.find((a) => a.id === assistant)?.suggestions ?? [])
    .map((g) => ({ ...g, questions: g.questions.filter((q) => !starters.includes(q)) }))
    .filter((g) => g.questions.length > 0)

  function received(out: ChatOut) {
    setConversationId(out.conversation_id)
    setTurns((t) => [...t, { who: 'assistant', text: out.answer, actions: out.actions, pending: out.pending ?? [] }])
    // The assistant may have changed the cart, an order or a rider: refresh what the app shows.
    const done = out.actions.filter((a) => a.status === 'ok').map((a) => a.tool)
    if (done.includes('add_to_cart')) queryClient.invalidateQueries({ queryKey: ['cart'] })
    if (done.some((tool) => BATCH_ACTIONS.has(tool))) {
      queryClient.invalidateQueries({ queryKey: ['ai', 'insights'] })
      queryClient.invalidateQueries({ queryKey: ['admin'] })
    } else if (done.some((tool) => STORE_ACTIONS.has(tool))) {
      queryClient.invalidateQueries({ queryKey: ['partner'] })
      queryClient.invalidateQueries({ queryKey: ['ai', 'approvals'] })
    } else if (done.some((tool) => RIDER_ACTIONS.has(tool))) {
      queryClient.invalidateQueries({ queryKey: ['admin'] })
      queryClient.invalidateQueries({ queryKey: ['ai', 'actions'] })
      queryClient.invalidateQueries({ queryKey: ['ai', 'insights'] })
    } else if (done.some((tool) => tool.startsWith('request_'))) {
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
    void run(() => sendMessage({ message: text, assistant, conversation_id: conversationId, place, order_id: orderId, store_id: storeId }))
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

  if (!user)
    return (
      <p className="notice">
        <Link to="/login">Log in</Link> to use the assistant.
      </p>
    )
  if (status.isPending) return <p className="muted small">Checking the assistant…</p>
  if (status.isError) return <p className="notice">Couldn't reach the assistant. Please try again.</p>
  if (!status.data.configured) return <p className="notice">The AI assistant isn't set up yet. Everything else in QuickServe works as usual.</p>
  if (!available) return <p className="notice">This assistant isn't available for your account.</p>
  return (
    <>
      {status.data.offline && (
        <p className="notice small" role="note">
          <strong>Offline demo.</strong> No AI model is connected: simple rules pick the tools and answer from QuickServe's real data, so only plain questions like the suggestions work. Confirmations and permission checks are real.
        </p>
      )}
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
            {suggestions.length > 0 && <SuggestionList groups={suggestions} disabled={!ready || busy} onPick={send} />}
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
        {busy && (
          <Suspense fallback={<p className="muted small">Thinking…</p>}>
            <ThinkingLoader label="Thinking" colors={{ work: PALETTE.maroon, done: PALETTE.green, error: PALETTE.danger }} />
          </Suspense>
        )}
        <div ref={end} />
      </div>
      {turns.length > 0 && suggestions.length > 0 && (
        <div className="suggest-more">
          <button type="button" className="link-btn small" aria-expanded={showSuggestions} onClick={() => setShowSuggestions((v) => !v)}>
            {showSuggestions ? 'Hide suggested questions' : 'Suggested questions'}
          </button>
          {showSuggestions && (
            <SuggestionList
              groups={suggestions}
              disabled={!ready || busy}
              onPick={(q) => {
                setShowSuggestions(false)
                send(q)
              }}
            />
          )}
        </div>
      )}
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
      <p className="muted tiny">{footnote}</p>
    </>
  )
}

type SuggestionGroup = { topic: string; questions: string[] }

/**
 * Questions the assistant answers well, grouped by topic, to tap instead of
 * typing. The server sends them per assistant and role
 * (app/modules/ai/suggestions.py), and a test checks each one reaches the
 * right tool.
 */
function SuggestionList({ groups, disabled, onPick }: { groups: SuggestionGroup[]; disabled: boolean; onPick: (q: string) => void }) {
  return (
    <div className="suggestions" role="group" aria-label="Suggested questions">
      {groups.map((g) => (
        <section key={g.topic} aria-label={g.topic}>
          <h3 className="eyebrow">{g.topic}</h3>
          <ul>
            {g.questions.map((q) => (
              <li key={q}>
                <button type="button" className="suggest-q" disabled={disabled} onClick={() => onPick(q)}>
                  {q}
                </button>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  )
}
