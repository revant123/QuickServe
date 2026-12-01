import { useState } from 'react'
import { Link, useParams } from 'react-router'
import { ErrorBox, Loading } from '../../components/ui'
import { rupees } from '../../lib/money'
import {
  ACTION_LABEL,
  AVAILABILITY_LABEL,
  DOCUMENT_LABEL,
  VERIFICATION_LABEL,
  actionsFor,
  initials,
  useRider,
  type RiderDetail,
  type StatusAction,
} from './api'
import { StatusDialog, VerifyDialog } from './dialogs'
import { RatingsSection } from './reviews'

const when = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' }) : '—'

const STATUS_WORD: Record<RiderDetail['account_status'], string> = {
  PENDING_VERIFICATION: 'Pending verification',
  ACTIVE: 'Active',
  SUSPENDED: 'Suspended',
  DEACTIVATED: 'Deactivated',
}

export function RiderProfilePage() {
  const { userId = '' } = useParams()
  const rider = useRider(userId)
  if (rider.isPending) return <Loading label="Loading the rider" />
  if (rider.isError) return <ErrorBox error={rider.error} onRetry={() => rider.refetch()} />
  return <Profile r={rider.data} />
}

function Profile({ r }: { r: RiderDetail }) {
  const [status, setStatus] = useState<StatusAction | null>(null)
  const [verify, setVerify] = useState<boolean | null>(null)
  const v = r.verification
  const successRate = r.total_deliveries ? Math.round((r.completed_deliveries / r.total_deliveries) * 100) : null
  return (
    <div className="stack">
      <Link to="/admin/riders" className="link-btn small">
        ← All riders
      </Link>
      <section className="panel">
        <div className="panel-body rider-head">
          <span className="avatar big" aria-hidden="true">
            {initials(r.name)}
          </span>
          <div className="grow">
            <h1 className="page-title">{r.name}</h1>
            <p className="muted">
              <span className="mono">{r.rider_code}</span> · joined {when(r.joined_at)}
              {r.is_demo_fleet && <span className="tag soft"> Demo fleet</span>}
            </p>
            <div className="row">
              <span className={`badge av-${r.availability}`}>{AVAILABILITY_LABEL[r.availability]}</span>
              <span className={`badge ver-${r.verification_status}`}>Documents: {VERIFICATION_LABEL[r.verification_status]}</span>
            </div>
          </div>
        </div>
      </section>

      <div className="grid-2">
        <section className="panel" aria-labelledby="contact">
          <div className="panel-body stack">
            <h2 id="contact" className="section-title">
              Personal and contact
            </h2>
            <dl className="facts">
              <dt>Email</dt>
              <dd>{r.email}</dd>
              <dt>Phone</dt>
              <dd className="mono">{r.phone ?? 'Not given'}</dd>
              <dt>Last seen</dt>
              <dd>{when(r.last_seen_at)}</dd>
            </dl>
          </div>
        </section>
        <section className="panel" aria-labelledby="vehicle">
          <div className="panel-body stack">
            <h2 id="vehicle" className="section-title">
              Vehicle
            </h2>
            <dl className="facts">
              <dt>Type</dt>
              <dd>{r.vehicle === 'BIKE' ? 'Motorbike' : 'Bicycle'}</dd>
              <dt>Registration</dt>
              <dd className="mono">{v.vehicle_number ?? '—'}</dd>
              <dt>Bag holds</dt>
              <dd>
                {r.max_orders} order{r.max_orders === 1 ? '' : 's'}
              </dd>
            </dl>
          </div>
        </section>
      </div>

      <section className="panel" aria-labelledby="verification">
        <div className="panel-body stack">
          <h2 id="verification" className="section-title">
            Verification
          </h2>
          <dl className="facts">
            <dt>Status</dt>
            <dd>
              <span className={`badge ver-${v.status}`}>{VERIFICATION_LABEL[v.status]}</span>
            </dd>
            <dt>Document</dt>
            <dd>{v.document_type ? `${DOCUMENT_LABEL[v.document_type]} ending ${v.document_last4}` : 'None recorded'}</dd>
            <dt>Submitted</dt>
            <dd>{when(v.submitted_at)}</dd>
            <dt>Checked</dt>
            <dd>{v.reviewed_at ? `${when(v.reviewed_at)}${v.reviewed_by ? ` by ${v.reviewed_by}` : ''}` : '—'}</dd>
            {v.rejection_reason && (
              <>
                <dt>Rejected because</dt>
                <dd>{v.rejection_reason}</dd>
              </>
            )}
          </dl>
          <p className="muted small">Document images can't be stored yet: that needs file storage (for example S3 or Cloudflare R2). Only the last 4 characters of a number are kept.</p>
          {v.status === 'PENDING' && (
            <div className="row nowrap">
              <button type="button" className="btn" onClick={() => setVerify(true)}>
                Approve documents
              </button>
              <button type="button" className="btn ghost danger" onClick={() => setVerify(false)}>
                Reject
              </button>
            </div>
          )}
        </div>
      </section>

      <section className="panel" aria-labelledby="account">
        <div className="panel-body stack">
          <h2 id="account" className="section-title">
            Account status: {STATUS_WORD[r.account_status]}
          </h2>
          {r.on_delivery && r.account_status !== 'ACTIVE' && <p className="notice">Finishing a trip that was already in hand. No new deliveries will be given.</p>}
          <div className="row">
            {actionsFor(r).map((a) => (
              <button key={a} type="button" className={`btn ${a === 'SUSPEND' || a === 'DEACTIVATE' ? 'ghost danger' : ''}`} onClick={() => setStatus(a)}>
                {ACTION_LABEL[a]}
              </button>
            ))}
          </div>
          <h3 className="dish-name">History</h3>
          {r.status_history.length === 0 ? (
            <p className="muted small">No changes recorded.</p>
          ) : (
            <ol className="timeline">
              {r.status_history.map((h, i) => (
                <li key={i}>
                  <strong>
                    {h.from_status ? `${STATUS_WORD[h.from_status]} → ` : ''}
                    {STATUS_WORD[h.to_status]}
                  </strong>
                  <span className="muted small">
                    {' '}
                    · {when(h.created_at)} · {h.changed_by}
                  </span>
                  <p className="small">{h.reason}</p>
                </li>
              ))}
            </ol>
          )}
        </div>
      </section>

      <RatingsSection userId={r.user_id} />

      <section className="panel" aria-labelledby="deliveries">
        <div className="panel-body stack">
          <h2 id="deliveries" className="section-title">
            Deliveries
          </h2>
          <div className="stat-cards">
            <div className="stat-card static">
              <span className="stat-value">{r.total_deliveries}</span>
              <span className="stat-label">Assigned</span>
            </div>
            <div className="stat-card static go">
              <span className="stat-value">{r.completed_deliveries}</span>
              <span className="stat-label">Completed</span>
            </div>
            <div className="stat-card static stop">
              <span className="stat-value">{r.cancelled_deliveries}</span>
              <span className="stat-label">Cancelled</span>
            </div>
            <div className="stat-card static">
              <span className="stat-value">{successRate === null ? '–' : `${successRate}%`}</span>
              <span className="stat-label">Completed of assigned</span>
            </div>
          </div>
          <p className="muted small">Cancelled counts every assigned order that was later cancelled or rejected, including ones that weren't the rider's fault.</p>
          {r.recent_deliveries.length === 0 ? (
            <p className="muted small">No deliveries yet.</p>
          ) : (
            <div className="table-scroll">
              <table className="data-table">
                <caption className="visually-hidden">The rider's last 20 deliveries</caption>
                <thead>
                  <tr>
                    <th scope="col">Order</th>
                    <th scope="col">Restaurant</th>
                    <th scope="col">Status</th>
                    <th scope="col">Assigned</th>
                    <th scope="col">Delivered</th>
                    <th scope="col" className="num">
                      Km
                    </th>
                    <th scope="col" className="num">
                      Pay
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {r.recent_deliveries.map((d) => (
                    <tr key={d.order_id}>
                      <td className="mono">#{d.order_id.slice(0, 8)}</td>
                      <td>{d.restaurant}</td>
                      <td>{d.status.replaceAll('_', ' ').toLowerCase()}</td>
                      <td>{when(d.assigned_at)}</td>
                      <td>{when(d.delivered_at)}</td>
                      <td className="num">{d.distance_km ?? '—'}</td>
                      <td className="num">{d.rider_pay ? rupees(d.rider_pay) : '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>
      {status && <StatusDialog userId={r.user_id} name={r.name} action={status} onClose={() => setStatus(null)} />}
      {verify !== null && <VerifyDialog userId={r.user_id} name={r.name} approve={verify} onClose={() => setVerify(null)} />}
    </div>
  )
}
