import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { ErrorBox, Loading } from '../../components/ui'
import { useApprovals, useAssistantActions, useDecide, useTickets, useUpdateTicket, type Approval, type AssistantAction, type Ticket, type TicketStatus } from '../../ai/api'
import { Modal } from '../riders/dialogs'
import { when } from '../tracking/api'

const APPROVAL_VIEWS: { label: string; status: string | null }[] = [
  { label: 'Waiting for you', status: 'PENDING' },
  { label: 'All recent', status: null },
]
const APPROVAL_STATUS: Record<string, string> = {
  PENDING: 'Waiting',
  APPROVED: 'Approved',
  EXECUTED: 'Done',
  REJECTED: 'Declined',
  FAILED: "Couldn't be done",
  EXPIRED: 'Expired',
}
const ACTION_LABEL: Record<string, string> = { suspend_rider: 'Suspend rider', reassign_trip: 'Take a trip back' }
const ACTION_STATUS: Record<string, string> = {
  PENDING: 'Waiting for their OK',
  APPROVED: 'Approved',
  EXECUTED: 'Done',
  REJECTED: 'They said no',
  FAILED: "Couldn't be done",
  EXPIRED: 'Not answered',
}
const TICKET_VIEWS: { label: string; status: TicketStatus | null }[] = [
  { label: 'Open', status: 'OPEN' },
  { label: 'In progress', status: 'IN_PROGRESS' },
  { label: 'Resolved', status: 'RESOLVED' },
  { label: 'All', status: null },
]
const CATEGORY: Record<string, string> = {
  ORDER_DELAY: 'Late order',
  MISSING_OR_WRONG_ITEM: 'Missing or wrong item',
  FOOD_QUALITY: 'Food quality',
  REFUND: 'Refund',
  CANCELLATION: 'Cancellation',
  PAYMENT: 'Payment',
  RIDER: 'Rider',
  OTHER: 'Other',
}
const NEXT: Record<TicketStatus, TicketStatus[]> = {
  OPEN: ['IN_PROGRESS', 'RESOLVED', 'CLOSED'],
  IN_PROGRESS: ['RESOLVED', 'CLOSED', 'OPEN'],
  RESOLVED: ['OPEN'],
  CLOSED: ['OPEN'],
}
const TICKET_WORD: Record<TicketStatus, string> = { OPEN: 'Open', IN_PROGRESS: 'In progress', RESOLVED: 'Resolved', CLOSED: 'Closed' }

/**
 * What the AI assistants passed to a person: requests that need an admin's
 * decision (cancelling an order the restaurant already accepted), rider
 * actions admins confirmed in the operations assistant (an audit trail), and
 * support tickets. The assistant never decides these; approving runs the same
 * service an admin would use by hand.
 */
export function RequestsPage() {
  const [aView, setAView] = useState(0)
  const [tView, setTView] = useState(0)
  const approvals = useApprovals(APPROVAL_VIEWS[aView]!.status)
  const tickets = useTickets(TICKET_VIEWS[tView]!.status)
  const actions = useAssistantActions()
  return (
    <div className="stack">
      <div>
        <h1 className="page-title">Requests</h1>
        <p className="muted small">
          What the AI assistants handed to a person. They never cancel an accepted order or refund one on their own: you decide here, and approving cancels it through the normal
          order rules (with a full refund). The customer is notified either way. Store owners' kitchen-limit requests wait here too. Rider actions from the operations assistant are listed, with who confirmed each.
        </p>
      </div>

      <section aria-labelledby="approvals-title" className="stack">
        <h2 id="approvals-title" className="section-title">
          Needs a decision
        </h2>
        <div className="chips" role="group" aria-label="Show requests">
          {APPROVAL_VIEWS.map((v, i) => (
            <button key={v.label} type="button" className="chip" aria-pressed={aView === i} onClick={() => setAView(i)}>
              {v.label}
            </button>
          ))}
        </div>
        {approvals.isPending ? (
          <Loading label="Loading requests" />
        ) : approvals.isError ? (
          <ErrorBox error={approvals.error} onRetry={() => approvals.refetch()} />
        ) : approvals.data.length === 0 ? (
          <p className="notice">{aView === 0 ? 'Nothing waiting for a decision.' : 'No requests yet.'}</p>
        ) : (
          <ul className="plain-list stack">
            {approvals.data.map((a) => (
              <ApprovalCard key={a.id} a={a} />
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="actions-title" className="stack">
        <h2 id="actions-title" className="section-title">
          Rider actions through the assistant
        </h2>
        <p className="muted small">Suspensions and trips taken back that an admin asked for in the operations assistant. Each one ran only after that admin confirmed it.</p>
        {actions.isPending ? (
          <Loading label="Loading actions" />
        ) : actions.isError ? (
          <ErrorBox error={actions.error} onRetry={() => actions.refetch()} />
        ) : actions.data.length === 0 ? (
          <p className="notice">None yet.</p>
        ) : (
          <ul className="plain-list stack" aria-label="Rider actions">
            {actions.data.map((a) => (
              <ActionCard key={a.id} a={a} />
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="tickets-title" className="stack">
        <h2 id="tickets-title" className="section-title">
          Support tickets
        </h2>
        <div className="chips" role="group" aria-label="Show tickets">
          {TICKET_VIEWS.map((v, i) => (
            <button key={v.label} type="button" className="chip" aria-pressed={tView === i} onClick={() => setTView(i)}>
              {v.label}
            </button>
          ))}
        </div>
        {tickets.isPending ? (
          <Loading label="Loading tickets" />
        ) : tickets.isError ? (
          <ErrorBox error={tickets.error} onRetry={() => tickets.refetch()} />
        ) : tickets.data.length === 0 ? (
          <p className="notice">No tickets here.</p>
        ) : (
          <ul className="plain-list stack">
            {tickets.data.map((t) => (
              <TicketCard key={t.id} t={t} />
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}

function ApprovalCard({ a }: { a: Approval }) {
  const [deciding, setDeciding] = useState<boolean | null>(null)
  return (
    <li className="review-card">
      <div className="row between">
        <div className="row">
          <strong>{a.action === 'refund_order' ? 'Cancel and refund' : a.action === 'kitchen_capacity' ? 'Kitchen limit' : 'Cancel order'}</strong>
          <span className={`badge req-${a.status}`}>{APPROVAL_STATUS[a.status] ?? a.status}</span>
        </div>
        <span className="muted small">{when(a.created_at)}</span>
      </div>
      <p>{a.summary}</p>
      {a.entity_type === 'restaurant' ? (
        <p className="small">
          Store owner: <strong>{a.requester_name}</strong> · via the store assistant
        </p>
      ) : (
        <p className="small">
          Customer: <strong>{a.requester_name}</strong> · order <span className="mono">#{a.entity_id.slice(0, 8)}</span> · via the {a.requesting_agent.replace('_', ' ')}{' '}
          assistant
        </p>
      )}
      {a.reason && <p className="small">Their reason: “{a.reason}”</p>}
      {a.status === 'PENDING' ? (
        <>
          <p className="muted small">Expires {when(a.expires_at)} if nobody decides.</p>
          <div className="row">
            <button type="button" className="btn small-btn" onClick={() => setDeciding(true)}>
              Approve
            </button>
            <button type="button" className="btn ghost small-btn" onClick={() => setDeciding(false)}>
              Decline
            </button>
          </div>
        </>
      ) : (
        <p className="muted small">
          {a.decided_at && `Decided ${when(a.decided_at)}. `}
          {a.decision_note && `Note: ${a.decision_note}. `}
          {a.result}
        </p>
      )}
      {deciding !== null && <DecideDialog a={a} approve={deciding} onClose={() => setDeciding(null)} />}
    </li>
  )
}

function ActionCard({ a }: { a: AssistantAction }) {
  return (
    <li className="review-card">
      <div className="row between">
        <div className="row">
          <strong>{ACTION_LABEL[a.action] ?? a.action}</strong>
          <span className={`badge req-${a.status}`}>{ACTION_STATUS[a.status] ?? a.status}</span>
        </div>
        <span className="muted small">{when(a.created_at)}</span>
      </div>
      <p>{a.summary}</p>
      <p className="small">
        Asked by <strong>{a.requester_name}</strong> ·{' '}
        <Link to={`/admin/riders/${a.entity_id}`}>rider profile</Link>
      </p>
      {a.status === 'FAILED' && a.result && <p className="muted small">{a.result}</p>}
    </li>
  )
}

function DecideDialog({ a, approve, onClose }: { a: Approval; approve: boolean; onClose: () => void }) {
  const [note, setNote] = useState('')
  const decide = useDecide()
  const store = a.entity_type === 'restaurant'
  function onSubmit(e: FormEvent) {
    e.preventDefault()
    decide.mutate({ id: a.id, approve, note }, { onSuccess: onClose })
  }
  return (
    <Modal title={approve ? (store ? 'Approve the new kitchen limit?' : 'Approve the cancellation?') : 'Decline the request?'} onClose={onClose}>
      <form onSubmit={onSubmit} className="stack">
        <p className="small">
          {store
            ? approve
              ? "The store's kitchen limit changes through the normal delivery settings. Bookings already made are kept. The store owner is notified."
              : 'Nothing changes. The store owner is told it was declined.'
            : approve
              ? 'The order is cancelled through the normal order rules and refunded in full. If it has moved on (the food is ready or out for delivery), nothing changes and you will see why.'
              : 'The order stays as it is. The customer is told it was declined.'}
        </p>
        <label htmlFor="decision-note" className="strong">
          {store ? 'Note for the store owner (optional)' : 'Note for the customer (optional)'}
        </label>
        <input id="decision-note" value={note} onChange={(e) => setNote(e.target.value)} maxLength={300} />
        {decide.isError && <ErrorBox error={decide.error} />}
        <div className="row">
          <button type="submit" className="btn small-btn" disabled={decide.isPending}>
            {approve ? (store ? 'Approve' : 'Approve and cancel') : 'Decline'}
          </button>
          <button type="button" className="btn ghost small-btn" onClick={onClose}>
            Back
          </button>
        </div>
      </form>
    </Modal>
  )
}

function TicketCard({ t }: { t: Ticket }) {
  const [moving, setMoving] = useState<TicketStatus | null>(null)
  return (
    <li className="review-card">
      <div className="row between">
        <div className="row">
          <strong>{CATEGORY[t.category] ?? t.category}</strong>
          <span className={`badge tk-${t.status}`}>{TICKET_WORD[t.status]}</span>
          {t.source === 'ai_assistant' && <span className="tag soft">From the assistant</span>}
        </div>
        <span className="muted small">{when(t.created_at)}</span>
      </div>
      <p className="small">
        {t.customer_name}
        {t.order_id && (
          <>
            {' '}
            · order <span className="mono">#{t.order_id.slice(0, 8)}</span>
          </>
        )}
        {t.restaurant_name && ` · ${t.restaurant_name}`}
      </p>
      <p>{t.description}</p>
      {t.resolution_note && <p className="muted small">Resolution: {t.resolution_note}</p>}
      <div className="row">
        {NEXT[t.status].map((s) => (
          <button key={s} type="button" className="btn ghost small-btn" onClick={() => setMoving(s)}>
            {s === 'OPEN' ? 'Reopen' : `Mark ${TICKET_WORD[s].toLowerCase()}`}
          </button>
        ))}
      </div>
      {moving && <MoveTicketDialog t={t} to={moving} onClose={() => setMoving(null)} />}
    </li>
  )
}

function MoveTicketDialog({ t, to, onClose }: { t: Ticket; to: TicketStatus; onClose: () => void }) {
  const [note, setNote] = useState('')
  const update = useUpdateTicket()
  const needsNote = to === 'RESOLVED' || to === 'CLOSED'
  function onSubmit(e: FormEvent) {
    e.preventDefault()
    update.mutate({ id: t.id, status: to, note }, { onSuccess: onClose })
  }
  return (
    <Modal title={`${to === 'OPEN' ? 'Reopen' : `Mark ${TICKET_WORD[to].toLowerCase()}`}: ${CATEGORY[t.category] ?? t.category}`} onClose={onClose}>
      <form onSubmit={onSubmit} className="stack">
        <label htmlFor="ticket-note" className="strong">
          {needsNote ? 'What was done (the customer can see this)' : 'Note (optional)'}
        </label>
        <input id="ticket-note" value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} required={needsNote} />
        {update.isError && <ErrorBox error={update.error} />}
        <div className="row">
          <button type="submit" className="btn small-btn" disabled={update.isPending}>
            Save
          </button>
          <button type="button" className="btn ghost small-btn" onClick={onClose}>
            Back
          </button>
        </div>
      </form>
    </Modal>
  )
}
