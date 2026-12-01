import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { ErrorBox, Loading } from '../../components/ui'
import {
  PROBLEM_SHORT,
  REPORT_LABEL,
  nextReportSteps,
  useReportQueue,
  useRiderReviews,
  useUpdateReport,
  type AdminReview,
  type ReportStatus,
} from './api'
import { Modal } from './dialogs'

const when = (iso: string) => new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })

function Stars({ n }: { n: number }) {
  return (
    <span className="stars" aria-label={`${n} star${n === 1 ? '' : 's'}`}>
      {'★'.repeat(n)}
      <span className="stars-off">{'★'.repeat(5 - n)}</span>
    </span>
  )
}

/** One review, as an admin sees it: who wrote it, the report and its investigation. */
export function ReviewCard({ r, showRider = false }: { r: AdminReview; showRider?: boolean }) {
  const [step, setStep] = useState<ReportStatus | null>(null)
  return (
    <li className={`review-card ${r.rating <= 2 ? 'negative' : ''}`}>
      <div className="row between">
        <div className="row">
          <Stars n={r.rating} />
          {r.report_status && <span className={`badge rep-${r.report_status}`}>Report: {REPORT_LABEL[r.report_status]}</span>}
          {r.problem_category && <span className="tag soft">{PROBLEM_SHORT[r.problem_category]}</span>}
        </div>
        <span className="muted small">{when(r.created_at)}</span>
      </div>
      {showRider && (
        <p className="small">
          Rider: <Link to={`/admin/riders/${r.rider_id}`}>{r.rider_name}</Link> <span className="mono">({r.rider_code})</span>
        </p>
      )}
      <p className="small">
        <strong>{r.customer_name}</strong> · order <span className="mono">#{r.order_id.slice(0, 8)}</span>
      </p>
      {r.comment && <p>“{r.comment}”</p>}
      {r.problem_details && <p className="small">Report: {r.problem_details}</p>}
      {r.events.length > 0 && (
        <ol className="timeline small">
          {r.events.map((e, i) => (
            <li key={i}>
              <strong>{REPORT_LABEL[e.to_status]}</strong> <span className="muted">· {when(e.created_at)} · {e.by}</span>
              <p>{e.note}</p>
            </li>
          ))}
        </ol>
      )}
      {r.report_status && (
        <div className="row">
          {nextReportSteps(r.report_status).map((s) => (
            <button key={s} type="button" className="btn ghost small-btn" onClick={() => setStep(s)}>
              {s === r.report_status ? 'Add a note' : s === 'INVESTIGATING' && r.report_status !== 'OPEN' ? 'Reopen' : `Mark ${REPORT_LABEL[s].toLowerCase()}`}
            </button>
          ))}
        </div>
      )}
      {step && <ReportDialog review={r} to={step} onClose={() => setStep(null)} />}
    </li>
  )
}

function ReportDialog({ review, to, onClose }: { review: AdminReview; to: ReportStatus; onClose: () => void }) {
  const [note, setNote] = useState('')
  const update = useUpdateReport(review.id)
  function submit(e: FormEvent) {
    e.preventDefault()
    update.mutate({ status: to, note: note.trim() }, { onSuccess: onClose })
  }
  return (
    <Modal title={`Report about ${review.rider_name}: ${REPORT_LABEL[to].toLowerCase()}`} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <p className="small">
          A report is a signal to look into, not proof. Hear from the rider too, and allow for traffic, weather and things outside their control. Nothing here changes the
          rider's account: suspending is a separate, deliberate step on their profile.
        </p>
        <label htmlFor="report-note" className="strong">
          {to === 'RESOLVED' ? 'What was found and done' : to === 'DISMISSED' ? 'Why it needs no action' : 'Note'}
        </label>
        <textarea id="report-note" rows={3} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} required minLength={5} />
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

/** The rider profile's ratings and reviews: summary, distribution, recent negatives, full history. */
export function RatingsSection({ userId }: { userId: string }) {
  const [stars, setStars] = useState<number | null>(null)
  const [reported, setReported] = useState<boolean | null>(null)
  const [page, setPage] = useState(1)
  const q = useRiderReviews(userId, { stars, reported, page })
  if (q.isPending) return <Loading label="Loading ratings" />
  if (q.isError) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />
  const { summary: s, recent_negative: negative, items, total } = q.data
  const max = Math.max(1, ...Object.values(s.distribution))
  const pages = Math.max(1, Math.ceil(total / q.data.page_size))
  return (
    <section className="panel" aria-labelledby="ratings">
      <div className="panel-body stack">
        <h2 id="ratings" className="section-title">
          Customer ratings and reviews
        </h2>
        <div className="ratings-top">
          <div>
            <p className="stat-value">{s.rating ?? '–'}★</p>
            <p className="muted small">
              {s.rating_count} rating{s.rating_count === 1 ? '' : 's'}
              {s.rating === null && s.rating_count > 0 ? ' (too few for an average yet)' : ''}
            </p>
            <p className="small">
              {s.complaints} complaint{s.complaints === 1 ? '' : 's'} · {s.open_reports} open
            </p>
          </div>
          <ul className="plain-list dist" aria-label="Ratings by stars">
            {Object.entries(s.distribution)
              .sort(([a], [b]) => Number(b) - Number(a))
              .map(([k, n]) => (
                <li key={k}>
                  <span className="small">{k}★</span>
                  <span className="bar" aria-hidden="true">
                    <span style={{ width: `${(n / max) * 100}%` }} />
                  </span>
                  <span className="small num">{n}</span>
                </li>
              ))}
          </ul>
        </div>
        <p className="muted small">Ratings inform a conversation; they never suspend anyone automatically.</p>

        {negative.length > 0 && (
          <>
            <h3 className="dish-name">Recent negative reviews (last 30 days)</h3>
            <ul className="plain-list stack">
              {negative.map((r) => (
                <ReviewCard key={r.id} r={r} />
              ))}
            </ul>
          </>
        )}

        <h3 className="dish-name">All reviews</h3>
        <div className="chips" role="group" aria-label="Filter reviews">
          <button type="button" className="chip" aria-pressed={stars === null && reported === null} onClick={() => (setStars(null), setReported(null), setPage(1))}>
            All
          </button>
          {[5, 4, 3, 2, 1].map((n) => (
            <button key={n} type="button" className="chip" aria-pressed={stars === n} onClick={() => (setStars(n), setReported(null), setPage(1))}>
              {n}★
            </button>
          ))}
          <button type="button" className="chip" aria-pressed={reported === true} onClick={() => (setReported(true), setStars(null), setPage(1))}>
            With a report
          </button>
        </div>
        {items.length === 0 ? (
          <p className="muted small">No reviews here yet.</p>
        ) : (
          <ul className="plain-list stack">
            {items.map((r) => (
              <ReviewCard key={r.id} r={r} />
            ))}
          </ul>
        )}
        {pages > 1 && (
          <div className="row">
            <button type="button" className="btn ghost small-btn" onClick={() => setPage(page - 1)} disabled={page <= 1}>
              Previous
            </button>
            <span className="small">
              Page {page} of {pages}
            </span>
            <button type="button" className="btn ghost small-btn" onClick={() => setPage(page + 1)} disabled={page >= pages}>
              Next
            </button>
          </div>
        )}
      </div>
    </section>
  )
}

const VIEWS: { label: string; statuses: ReportStatus[] }[] = [
  { label: 'Needs attention', statuses: ['OPEN', 'INVESTIGATING'] },
  { label: 'Resolved', statuses: ['RESOLVED'] },
  { label: 'Dismissed', statuses: ['DISMISSED'] },
]

/** Reported deliveries across all riders: the investigation queue, oldest first. */
export function ReportsPage() {
  const [view, setView] = useState(0)
  const [page, setPage] = useState(1)
  const q = useReportQueue(VIEWS[view]!.statuses, page)
  return (
    <div className="stack">
      <div>
        <h1 className="page-title">Rider reports</h1>
        <p className="muted small">Problems customers reported with a delivery. Oldest first, so nobody waits longest. Each is a signal to investigate, not proof.</p>
      </div>
      {q.data && (
        <div className="stat-cards">
          <div className="stat-card static warn">
            <span className="stat-value">{q.data.open}</span>
            <span className="stat-label">Open</span>
          </div>
          <div className="stat-card static busy">
            <span className="stat-value">{q.data.investigating}</span>
            <span className="stat-label">Investigating</span>
          </div>
        </div>
      )}
      <div className="chips" role="group" aria-label="Show">
        {VIEWS.map((v, i) => (
          <button key={v.label} type="button" className="chip" aria-pressed={view === i} onClick={() => (setView(i), setPage(1))}>
            {v.label}
          </button>
        ))}
      </div>
      {q.isPending ? (
        <Loading label="Loading reports" />
      ) : q.isError ? (
        <ErrorBox error={q.error} onRetry={() => q.refetch()} />
      ) : q.data.items.length === 0 ? (
        <p className="notice">{view === 0 ? 'Nothing needs attention. No open reports.' : 'None yet.'}</p>
      ) : (
        <ul className="plain-list stack">
          {q.data.items.map((r) => (
            <ReviewCard key={r.id} r={r} showRider />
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
