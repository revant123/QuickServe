import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router'
import { api, unwrap, type Schemas } from '../../api/client'
import { ErrorBox } from '../../components/ui'
import { rupees } from '../../lib/money'
import { initials } from '../riders/api'
import { Modal } from '../riders/dialogs'
import {
  STATUS_LABEL,
  STATUS_VERB,
  useAvatarUrl,
  useConvertCustomer,
  useCreateOwner,
  useOwnerStatus,
  type OwnerStatus,
  type PerformanceReport,
  type StorePerformance,
} from './api'
import { useQuery } from '@tanstack/react-query'

export function OwnerAvatar({ userId, name, has, big = false }: { userId: string; name: string; has: boolean; big?: boolean }) {
  const url = useAvatarUrl(userId, has)
  return url ? (
    <img src={url} alt={`${name}'s profile picture`} className={`avatar ${big ? 'big' : ''}`} />
  ) : (
    <span className={`avatar ${big ? 'big' : ''}`} aria-hidden="true">
      {initials(name)}
    </span>
  )
}

export function StatusBadge({ s }: { s: OwnerStatus }) {
  return <span className={`badge own-${s}`}>{STATUS_LABEL[s]}</span>
}

export function Pager({ page, size, total, onPage }: { page: number; size: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / size))
  return (
    <nav className="row between" aria-label="Pages">
      <span className="muted small" aria-live="polite">
        {total === 0 ? 0 : (page - 1) * size + 1}–{Math.min(total, page * size)} of {total}
      </span>
      <div className="row nowrap">
        <button type="button" className="btn ghost small-btn" onClick={() => onPage(page - 1)} disabled={page <= 1}>
          Previous
        </button>
        <span className="small">
          Page {page} of {pages}
        </span>
        <button type="button" className="btn ghost small-btn" onClick={() => onPage(page + 1)} disabled={page >= pages}>
          Next
        </button>
      </div>
    </nav>
  )
}

const CONSEQUENCE: Record<OwnerStatus, string> = {
  SUSPENDED: 'They lose access to every store at once, from their next click. Their store assignments are kept, so reactivating restores them.',
  DEACTIVATED:
    'They lose access, and their additional store assignments are removed (recorded in the history). This is refused while they are a primary manager: reassign those stores first. Orders and history are never deleted.',
  ACTIVE: 'They can manage their assigned stores again from their next click.',
}

export function OwnerStatusDialog({ userId, name, to, onClose }: { userId: string; name: string; to: OwnerStatus; onClose: () => void }) {
  const [reason, setReason] = useState('')
  const change = useOwnerStatus(userId)
  function submit(e: FormEvent) {
    e.preventDefault()
    change.mutate({ status: to, reason: reason.trim() }, { onSuccess: onClose })
  }
  return (
    <Modal title={`${STATUS_VERB[to]} ${name}?`} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <p className="small">{CONSEQUENCE[to]}</p>
        <label htmlFor="owner-reason" className="strong">
          Reason (kept in the history)
        </label>
        <textarea id="owner-reason" rows={3} maxLength={500} minLength={5} required value={reason} onChange={(e) => setReason(e.target.value)} />
        {change.isError && <ErrorBox error={change.error} />}
        <div className="row nowrap">
          <button type="submit" className={`btn ${to === 'ACTIVE' ? '' : 'danger'}`} disabled={reason.trim().length < 5 || change.isPending}>
            {change.isPending ? 'Saving…' : STATUS_VERB[to]}
          </button>
          <button type="button" className="btn ghost" onClick={onClose} disabled={change.isPending}>
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  )
}

type Person = Schemas['AdminUserOut']

/** "Add a store owner": a brand-new account, or an existing customer's account converted. */
export function AddOwnerDialog({ onClose }: { onClose: () => void }) {
  const [mode, setMode] = useState<'new' | 'convert'>('new')
  return (
    <Modal title="Add a store owner" onClose={onClose}>
      <div className="stack">
        <div className="chips" role="group" aria-label="How">
          <button type="button" className="chip" aria-pressed={mode === 'new'} onClick={() => setMode('new')}>
            New account
          </button>
          <button type="button" className="chip" aria-pressed={mode === 'convert'} onClick={() => setMode('convert')}>
            Convert a customer
          </button>
        </div>
        {mode === 'new' ? <CreateForm onClose={onClose} /> : <ConvertForm onClose={onClose} />}
      </div>
    </Modal>
  )
}

function CreateForm({ onClose }: { onClose: () => void }) {
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [phone, setPhone] = useState('')
  const create = useCreateOwner()
  const navigate = useNavigate()
  if (create.data) {
    const o = create.data.owner
    return (
      <div className="stack">
        <p>
          Created <strong>{o.name}</strong> ({o.owner_code}). Give them this one-time password privately (not by email or chat if you can avoid it). They must choose their own
          when they first log in.
        </p>
        <p className="temp-password mono" aria-label="One-time password">
          {create.data.temporary_password}
        </p>
        <p className="muted small">It won't be shown again. If it's lost, deactivate and create the account again.</p>
        <div className="row nowrap">
          <button type="button" className="btn" onClick={() => navigate(`/admin/store-owners/${o.user_id}`)}>
            Open profile to assign stores
          </button>
          <button type="button" className="btn ghost" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    )
  }
  return (
    <form
      className="stack"
      onSubmit={(e) => {
        e.preventDefault()
        create.mutate({ name: name.trim(), email: email.trim(), phone: phone.trim() })
      }}
    >
      <label htmlFor="new-name">Full name</label>
      <input id="new-name" value={name} onChange={(e) => setName(e.target.value)} required maxLength={100} />
      <label htmlFor="new-email">Email</label>
      <input id="new-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
      <label htmlFor="new-phone">Phone</label>
      <input id="new-phone" type="tel" value={phone} onChange={(e) => setPhone(e.target.value)} required placeholder="98765 43210" />
      <p className="muted small">If this email already has a customer account, convert it instead: one person, one account.</p>
      {create.isError && <ErrorBox error={create.error} />}
      <button type="submit" className="btn" disabled={!name.trim() || !email.trim() || !phone.trim() || create.isPending}>
        {create.isPending ? 'Creating…' : 'Create store owner'}
      </button>
    </form>
  )
}

function ConvertForm({ onClose }: { onClose: () => void }) {
  const [text, setText] = useState('')
  const [picked, setPicked] = useState<Person | null>(null)
  const [phone, setPhone] = useState('')
  const convert = useConvertCustomer()
  const navigate = useNavigate()
  const q = text.trim()
  const found = useQuery({
    queryKey: ['admin', 'users', 'customers', q],
    enabled: q.length >= 2,
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/admin/users', { params: { query: { q, role: 'CUSTOMER' } }, signal })),
  })
  return (
    <form
      className="stack"
      onSubmit={(e) => {
        e.preventDefault()
        if (!picked) return
        convert.mutate(
          { user_id: picked.id, phone: phone.trim() || null },
          {
            onSuccess: (o) => {
              onClose()
              navigate(`/admin/store-owners/${o.user_id}`)
            },
          },
        )
      }}
    >
      <label htmlFor="convert-q">Find the customer</label>
      <input id="convert-q" type="search" value={text} onChange={(e) => (setText(e.target.value), setPicked(null))} placeholder="Name or email" />
      {found.data && found.data.length === 0 && <p className="muted small">No customer matches.</p>}
      {found.data && found.data.length > 0 && !picked && (
        <ul className="plain-list">
          {found.data.slice(0, 8).map((p) => (
            <li key={p.id}>
              <button type="button" className="link-btn" onClick={() => setPicked(p)}>
                {p.name} · {p.email}
              </button>
            </li>
          ))}
        </ul>
      )}
      {picked && (
        <>
          <p>
            <strong>{picked.name}</strong> ({picked.email}) becomes a store owner. Same account: their past orders stay theirs. They'll use the partner app from now on, so
            this is refused while they have an order in progress.
          </p>
          <label htmlFor="convert-phone">Phone (needed if the account has none)</label>
          <input id="convert-phone" type="tel" value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="98765 43210" />
        </>
      )}
      {convert.isError && <ErrorBox error={convert.error} />}
      <button type="submit" className="btn" disabled={!picked || convert.isPending}>
        {convert.isPending ? 'Converting…' : 'Convert to store owner'}
      </button>
    </form>
  )
}

// ---------- performance ----------

export const PERIODS = [7, 30, 90]

function Row({ s, label }: { s: StorePerformance; label?: string }) {
  return (
    <tr>
      <th scope="row">
        {label ?? s.name}
        {s.is_primary === false && <span className="tag soft">Additional</span>}
      </th>
      <td className="num">{s.orders}</td>
      <td className="num">{s.delivered}</td>
      <td className="num">{s.cancelled_or_rejected}</td>
      <td className="num">{s.missed}</td>
      <td className="num">{s.completion_rate == null ? '—' : `${Math.round(s.completion_rate * 100)}%`}</td>
      <td className="num">{rupees(s.food_sales)}</td>
      <td className="num">{s.avg_order_value == null ? '—' : rupees(s.avg_order_value)}</td>
      <td className="num">{s.avg_prep_minutes == null ? '—' : `${s.avg_prep_minutes} min`}</td>
      <td className="num">{s.rating == null ? (s.rating_count ? `${s.rating_count} so far` : 'New') : `${s.rating}★ (${s.rating_count})`}</td>
    </tr>
  )
}

export function PerformanceTable({ report }: { report: PerformanceReport }) {
  if (report.stores.length === 0) return <p className="notice">No stores assigned, so nothing to report.</p>
  return (
    <div className="table-scroll">
      <table className="data-table">
        <caption className="visually-hidden">Store performance over the last {report.days} days</caption>
        <thead>
          <tr>
            <th scope="col">Store</th>
            <th scope="col" className="num">
              Orders
            </th>
            <th scope="col" className="num">
              Delivered
            </th>
            <th scope="col" className="num">
              Cancelled / rejected
            </th>
            <th scope="col" className="num">
              Missed
            </th>
            <th scope="col" className="num">
              Completion
            </th>
            <th scope="col" className="num">
              Food sales
            </th>
            <th scope="col" className="num">
              Avg order
            </th>
            <th scope="col" className="num">
              Prep time
            </th>
            <th scope="col" className="num">
              Rating
            </th>
          </tr>
        </thead>
        <tbody>
          {report.stores.map((s) => (
            <Row key={s.store_id} s={s} />
          ))}
          {report.totals && <Row s={report.totals} label="All stores" />}
        </tbody>
      </table>
    </div>
  )
}
