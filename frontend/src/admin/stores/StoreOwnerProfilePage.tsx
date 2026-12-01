import { useRef, useState } from 'react'
import { Link, useParams } from 'react-router'
import { ErrorBox, Loading } from '../../components/ui'
import { Modal } from '../riders/dialogs'
import {
  ACTION_LABEL,
  STATUS_LABEL,
  STATUS_VERB,
  day,
  nextStatuses,
  useAvatarUpload,
  useOwner,
  useOwnerPerformance,
  useStores,
  useUnassign,
  when,
  type AssignedStore,
  type OwnerDetail,
  type OwnerStatus,
} from './api'
import { AssignDialog, ReassignDialog } from './StoreAssignmentPage'
import { OwnerAvatar, OwnerStatusDialog, PERIODS, PerformanceTable, StatusBadge } from './parts'

export function StoreOwnerProfilePage() {
  const { userId = '' } = useParams()
  const owner = useOwner(userId)
  if (owner.isPending) return <Loading label="Loading the store owner" />
  if (owner.isError) return <ErrorBox error={owner.error} onRetry={() => owner.refetch()} />
  return <Profile o={owner.data} />
}

function Profile({ o }: { o: OwnerDetail }) {
  const [status, setStatus] = useState<OwnerStatus | null>(null)
  const [assigning, setAssigning] = useState(false)
  return (
    <div className="stack">
      <Link to="/admin/store-owners" className="small">
        ← All store owners
      </Link>
      <section className="panel" aria-labelledby="owner-name">
        <div className="panel-body stack">
          <div className="rider-head">
            <OwnerAvatar userId={o.user_id} name={o.name} has={o.has_avatar} big />
            <div className="grow">
              <h1 id="owner-name" className="page-title">
                {o.name}
              </h1>
              <p className="row nowrap">
                <span className="mono">{o.owner_code}</span>
                <StatusBadge s={o.account_status} />
                {o.must_change_password && <span className="tag soft">Hasn't set a password yet</span>}
              </p>
            </div>
            <div className="row nowrap">
              {nextStatuses(o.account_status).map((s) => (
                <button key={s} type="button" className={`btn ${s === 'ACTIVE' ? '' : 'ghost'} small-btn`} onClick={() => setStatus(s)}>
                  {STATUS_VERB[s]}
                </button>
              ))}
            </div>
          </div>
          <dl className="facts">
            <dt>Email</dt>
            <dd>{o.email}</dd>
            <dt>Phone</dt>
            <dd>{o.phone ?? '—'}</dd>
            <dt>Account created</dt>
            <dd>{day(o.created_at)}</dd>
            <dt>Store owner since</dt>
            <dd>{day(o.owner_since)}</dd>
            <dt>Assigned stores</dt>
            <dd>
              {o.stores.length} ({o.stores.filter((s) => s.is_primary).length} as primary)
            </dd>
          </dl>
          <PictureControls userId={o.user_id} has={o.has_avatar} />
        </div>
      </section>

      <section className="panel" aria-labelledby="owner-stores">
        <div className="panel-body stack">
          <div className="row between">
            <h2 id="owner-stores" className="section-title">
              Assigned stores
            </h2>
            {o.account_status === 'ACTIVE' ? (
              <button type="button" className="btn small-btn" onClick={() => setAssigning(true)}>
                Assign stores
              </button>
            ) : (
              <span className="muted small">Only active store owners can be given stores.</span>
            )}
          </div>
          {o.account_status === 'SUSPENDED' && o.stores.some((s) => s.is_primary) && (
            <p className="notice warn">Suspended while primary manager of {o.stores.filter((s) => s.is_primary).length} store(s): nobody may be answering their orders.</p>
          )}
          {o.stores.length === 0 ? <p className="notice">No stores assigned yet.</p> : <StoreList owner={o} />}
        </div>
      </section>

      <PerformanceSection userId={o.user_id} />

      <section className="panel" aria-labelledby="owner-history">
        <div className="panel-body stack">
          <h2 id="owner-history" className="section-title">
            History
          </h2>
          <h3 className="strong">Account status</h3>
          <ol className="timeline small">
            {o.status_history.map((h, i) => (
              <li key={i}>
                <strong>{h.from_status ? `${STATUS_LABEL[h.from_status]} → ` : ''}{STATUS_LABEL[h.to_status]}</strong>{' '}
                <span className="muted">
                  · {when(h.created_at)} · {h.by}
                </span>
                <p>{h.reason}</p>
              </li>
            ))}
          </ol>
          <h3 className="strong">Store assignments</h3>
          {o.assignment_history.length === 0 ? (
            <p className="muted small">None yet.</p>
          ) : (
            <ol className="timeline small">
              {o.assignment_history.map((h, i) => (
                <li key={i}>
                  <strong>{ACTION_LABEL[h.action]}</strong>: {h.store_name}{' '}
                  <span className="muted">
                    · {when(h.created_at)} · {h.by}
                  </span>
                  {h.note && <p>{h.note}</p>}
                </li>
              ))}
            </ol>
          )}
        </div>
      </section>

      {status && <OwnerStatusDialog userId={o.user_id} name={o.name} to={status} onClose={() => setStatus(null)} />}
      {assigning && <AssignDialog owner={{ user_id: o.user_id, name: o.name }} onClose={() => setAssigning(false)} />}
    </div>
  )
}

function StoreList({ owner }: { owner: OwnerDetail }) {
  const [removing, setRemoving] = useState<AssignedStore | null>(null)
  const [moving, setMoving] = useState<AssignedStore | null>(null)
  return (
    <>
      <ul className="plain-list stack">
        {owner.stores.map((s) => (
          <li key={s.store_id} className="review-card row between">
            <div>
              <strong>{s.name}</strong> {s.is_primary ? <span className="badge own-ACTIVE">Primary</span> : <span className="tag soft">Additional</span>}
              {!s.is_open && <span className="tag soft">Not accepting orders</span>}
              <p className="muted small">
                {s.address} · since {day(s.assigned_at)} · {s.other_managers} other manager{s.other_managers === 1 ? '' : 's'}
              </p>
            </div>
            <div className="row nowrap">
              <button type="button" className="btn ghost small-btn" onClick={() => setMoving(s)}>
                Reassign
              </button>
              <button type="button" className="btn ghost small-btn" onClick={() => setRemoving(s)}>
                Remove
              </button>
            </div>
          </li>
        ))}
      </ul>
      {removing && <RemoveDialog owner={owner} store={removing} onClose={() => setRemoving(null)} />}
      {moving && <ReassignDialog storeId={moving.store_id} storeName={moving.name} from={{ user_id: owner.user_id, name: owner.name }} onClose={() => setMoving(null)} />}
    </>
  )
}

function RemoveDialog({ owner, store, onClose }: { owner: OwnerDetail; store: AssignedStore; onClose: () => void }) {
  const unassign = useUnassign()
  // The store's other managers: one must take over if this owner is the primary.
  const others = useStores({ q: store.name, attentionOnly: false, page: 1 })
  const row = others.data?.items.find((r) => r.store_id === store.store_id)
  const candidates = (row?.managers ?? []).filter((m) => m.user_id !== owner.user_id && m.account_status === 'ACTIVE')
  const [successor, setSuccessor] = useState('')
  const needsSuccessor = store.is_primary
  return (
    <Modal title={`Remove ${store.name} from ${owner.name}?`} onClose={onClose}>
      <div className="stack">
        <p className="small">{owner.name} loses access to this store from their next click. The history keeps the record.</p>
        {needsSuccessor &&
          (candidates.length === 0 ? (
            <p className="notice warn">They are this store's primary and only active manager. Use Reassign to hand it to someone else instead.</p>
          ) : (
            <label className="stack">
              <span className="strong">Who becomes the primary manager?</span>
              <select value={successor} onChange={(e) => setSuccessor(e.target.value)} required>
                <option value="">Choose…</option>
                {candidates.map((m) => (
                  <option key={m.user_id} value={m.user_id}>
                    {m.name} ({m.owner_code})
                  </option>
                ))}
              </select>
            </label>
          ))}
        {unassign.isError && <ErrorBox error={unassign.error} />}
        <div className="row nowrap">
          <button
            type="button"
            className="btn danger"
            disabled={unassign.isPending || (needsSuccessor && !successor)}
            onClick={() =>
              unassign.mutate({ userId: owner.user_id, storeId: store.store_id, newPrimaryId: successor || undefined }, { onSuccess: onClose })
            }
          >
            {unassign.isPending ? 'Removing…' : 'Remove'}
          </button>
          <button type="button" className="btn ghost" onClick={onClose}>
            Cancel
          </button>
        </div>
      </div>
    </Modal>
  )
}

function PictureControls({ userId, has }: { userId: string; has: boolean }) {
  const input = useRef<HTMLInputElement>(null)
  const upload = useAvatarUpload(`/api/v1/admin/store-owners/${userId}/avatar`)
  return (
    <div className="row">
      <input
        ref={input}
        type="file"
        accept="image/png,image/jpeg,image/webp"
        className="visually-hidden"
        aria-label="Profile picture"
        onChange={(e) => {
          const file = e.target.files?.[0]
          if (file) upload.mutate(file)
          e.target.value = ''
        }}
      />
      <button type="button" className="btn ghost small-btn" onClick={() => input.current?.click()} disabled={upload.isPending}>
        {has ? 'Change picture' : 'Add picture'}
      </button>
      {has && (
        <button type="button" className="btn ghost small-btn" onClick={() => upload.mutate(null)} disabled={upload.isPending}>
          Remove picture
        </button>
      )}
      <span className="muted small">PNG, JPEG or WebP, up to 256 KB.</span>
      {upload.isError && <ErrorBox error={upload.error} />}
    </div>
  )
}

function PerformanceSection({ userId }: { userId: string }) {
  const [days, setDays] = useState(30)
  const report = useOwnerPerformance(userId, days)
  return (
    <section className="panel" aria-labelledby="owner-performance">
      <div className="panel-body stack">
        <div className="row between">
          <h2 id="owner-performance" className="section-title">
            Store performance
          </h2>
          <div className="chips" role="group" aria-label="Period">
            {PERIODS.map((d) => (
              <button key={d} type="button" className="chip" aria-pressed={days === d} onClick={() => setDays(d)}>
                {d} days
              </button>
            ))}
          </div>
        </div>
        <p className="muted small">Paid orders placed in the period. Completion = delivered ÷ (delivered + cancelled + rejected). Missed = rejected automatically because nobody accepted in time.</p>
        {report.isPending ? <Loading label="Loading performance" /> : report.isError ? <ErrorBox error={report.error} onRetry={() => report.refetch()} /> : <PerformanceTable report={report.data} />}
      </div>
    </section>
  )
}
