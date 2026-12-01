import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { ErrorBox, Loading } from '../../components/ui'
import { REPORT_LABEL } from '../riders/api'
import { Modal } from '../riders/dialogs'
import { ALERT_CONTEXT, ALERT_LABEL, nextAlertSteps, useAlerts, useUpdateAlert, when, type Alert, type AlertKind, type AlertStatus } from './api'

const VIEWS: { label: string; statuses: AlertStatus[] }[] = [
  { label: 'Needs attention', statuses: ['OPEN', 'INVESTIGATING'] },
  { label: 'Resolved', statuses: ['RESOLVED'] },
  { label: 'Dismissed', statuses: ['DISMISSED'] },
]
const KINDS = Object.keys(ALERT_LABEL) as AlertKind[]

export function AlertsPage() {
  const [view, setView] = useState(0)
  const [kind, setKind] = useState<AlertKind | null>(null)
  const [page, setPage] = useState(1)
  const q = useAlerts({ statuses: VIEWS[view]!.statuses, kind, page })
  return (
    <div className="stack">
      <div>
        <h1 className="page-title">Alerts</h1>
        <p className="muted small">
          Things the system noticed during deliveries. Each is a signal for a person to look into, never proof of wrongdoing, and nothing here changes a rider's account. GPS can be
          off by hundreds of metres, traffic stops everyone, and phones lose signal.
        </p>
      </div>
      <div className="chips" role="group" aria-label="Show">
        {VIEWS.map((v, i) => (
          <button key={v.label} type="button" className="chip" aria-pressed={view === i} onClick={() => (setView(i), setPage(1))}>
            {v.label}
          </button>
        ))}
      </div>
      <div className="chips" role="group" aria-label="Kind">
        <button type="button" className="chip" aria-pressed={kind === null} onClick={() => (setKind(null), setPage(1))}>
          All kinds
        </button>
        {KINDS.map((k) => (
          <button key={k} type="button" className="chip" aria-pressed={kind === k} onClick={() => (setKind(k), setPage(1))}>
            {ALERT_LABEL[k]}
          </button>
        ))}
      </div>
      {q.isPending ? (
        <Loading label="Loading alerts" />
      ) : q.isError ? (
        <ErrorBox error={q.error} onRetry={() => q.refetch()} />
      ) : q.data.items.length === 0 ? (
        <p className="notice">{view === 0 ? 'Nothing needs attention. No open alerts.' : 'None yet.'}</p>
      ) : (
        <ul className="plain-list stack">
          {q.data.items.map((a) => (
            <AlertCard key={a.id} a={a} />
          ))}
        </ul>
      )}
      {q.data && q.data.total > q.data.page_size && (
        <div className="row">
          <button type="button" className="btn ghost small-btn" onClick={() => setPage(page - 1)} disabled={page <= 1}>
            Previous
          </button>
          <button type="button" className="btn ghost small-btn" onClick={() => setPage(page + 1)} disabled={page * q.data.page_size >= q.data.total}>
            Next
          </button>
        </div>
      )}
    </div>
  )
}

export function AlertCard({ a }: { a: Alert }) {
  const [step, setStep] = useState<AlertStatus | null>(null)
  return (
    <li className="review-card">
      <div className="row between">
        <div className="row">
          <strong>{ALERT_LABEL[a.kind]}</strong>
          <span className={`badge rep-${a.status}`}>{REPORT_LABEL[a.status]}</span>
          {a.still_happening && (a.status === 'OPEN' || a.status === 'INVESTIGATING') && <span className="tag soft">Still happening</span>}
        </div>
        <span className="muted small">{when(a.first_seen_at)}</span>
      </div>
      <p className="small">
        Rider: <Link to={`/admin/riders/${a.rider_id}`}>{a.rider_name}</Link> <span className="mono">({a.rider_code})</span>
        {a.order_id && (
          <>
            {' '}
            · order <span className="mono">#{a.order_id.slice(0, 8)}</span>
          </>
        )}
      </p>
      <p>{a.summary}</p>
      <p className="muted small">Could also be: {ALERT_CONTEXT[a.kind]}</p>
      {a.events.length > 0 && (
        <ol className="timeline small">
          {a.events.map((e, i) => (
            <li key={i}>
              <strong>{REPORT_LABEL[e.to_status]}</strong> <span className="muted">· {when(e.created_at)} · {e.by}</span>
              <p>{e.note}</p>
            </li>
          ))}
        </ol>
      )}
      <div className="row">
        {nextAlertSteps(a.status).map((s) => (
          <button key={s} type="button" className="btn ghost small-btn" onClick={() => setStep(s)}>
            {s === a.status ? 'Add a note' : s === 'INVESTIGATING' && a.status !== 'OPEN' ? 'Reopen' : `Mark ${REPORT_LABEL[s].toLowerCase()}`}
          </button>
        ))}
      </div>
      {step && <AlertDialog alert={a} to={step} onClose={() => setStep(null)} />}
    </li>
  )
}

function AlertDialog({ alert, to, onClose }: { alert: Alert; to: AlertStatus; onClose: () => void }) {
  const [note, setNote] = useState('')
  const update = useUpdateAlert(alert.id)
  function submit(e: FormEvent) {
    e.preventDefault()
    update.mutate({ status: to, note: note.trim() }, { onSuccess: onClose })
  }
  return (
    <Modal title={`${ALERT_LABEL[alert.kind]} · ${alert.rider_name}: ${REPORT_LABEL[to].toLowerCase()}`} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <p className="small">
          Hear from the rider before deciding, and allow for GPS accuracy, traffic, weather and connectivity. This only records what was found; suspending an account is a
          separate, deliberate step on the rider's profile.
        </p>
        <label htmlFor="alert-note" className="strong">
          {to === 'RESOLVED' ? 'What was found and done' : to === 'DISMISSED' ? 'Why it needs no action' : 'Note'}
        </label>
        <textarea id="alert-note" rows={3} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} required minLength={5} />
        {update.isError && <ErrorBox error={update.error} />}
        <div className="row nowrap">
          <button type="submit" className="btn" disabled={note.trim().length < 5 || update.isPending}>
            {update.isPending ? 'Saving…' : 'Save'}
          </button>
          <button type="button" className="btn ghost" onClick={onClose} disabled={update.isPending}>
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  )
}
