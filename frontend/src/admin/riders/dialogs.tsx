import { useQuery } from '@tanstack/react-query'
import { useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { api, unwrap, type Schemas } from '../../api/client'
import { ErrorBox } from '../../components/ui'
import { ACTION_LABEL, DOCUMENT_LABEL, useOnboard, useStatusChange, useVerificationDecision, type StatusAction } from './api'

/** A modal: focus moves in, Escape or the backdrop closes it, the page behind can't be used. */
export function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const id = useId()
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null
    box.current?.querySelector<HTMLElement>('input, textarea, select, button')?.focus()
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('keydown', onKey)
      before?.focus()
    }
  }, [onClose])
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div ref={box} className="modal" role="dialog" aria-modal="true" aria-labelledby={id}>
        <h2 id={id} className="section-title">
          {title}
        </h2>
        {children}
      </div>
    </div>
  )
}

const CONSEQUENCE: Record<StatusAction, string> = {
  ACTIVATE: 'They can go online and take deliveries straight away.',
  SUSPEND: "They'll be taken offline and get no new deliveries. A trip already in hand can be finished. Nothing is deleted.",
  REACTIVATE: 'They can go online and take deliveries again.',
  DEACTIVATE: "They'll stop riding. Their deliveries, ratings and history are kept, and the account can be reactivated later.",
}

/** Confirm a status change. A reason is required: it goes into the rider's history. */
export function StatusDialog({ userId, name, action, onClose }: { userId: string; name: string; action: StatusAction; onClose: () => void }) {
  const [reason, setReason] = useState('')
  const change = useStatusChange(userId)
  const label = ACTION_LABEL[action]
  function submit(e: FormEvent) {
    e.preventDefault()
    change.mutate({ action, reason: reason.trim() }, { onSuccess: onClose })
  }
  return (
    <Modal title={`${label} ${name}?`} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <p className="small">{CONSEQUENCE[action]}</p>
        <label htmlFor="status-reason" className="strong">
          Reason (kept in their history)
        </label>
        <textarea id="status-reason" value={reason} onChange={(e) => setReason(e.target.value)} rows={3} maxLength={300} required minLength={5} />
        {change.isError && <ErrorBox error={change.error} />}
        <div className="row nowrap">
          <button type="submit" className={`btn ${action === 'SUSPEND' || action === 'DEACTIVATE' ? 'danger' : ''}`} disabled={reason.trim().length < 5 || change.isPending}>
            {change.isPending ? 'Saving…' : `Yes, ${label.toLowerCase()}`}
          </button>
          <button type="button" className="btn ghost" onClick={onClose} disabled={change.isPending}>
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  )
}

/** Approve or reject submitted documents. Rejecting needs a reason the rider can act on. */
export function VerifyDialog({ userId, name, approve, onClose }: { userId: string; name: string; approve: boolean; onClose: () => void }) {
  const [reason, setReason] = useState('')
  const decide = useVerificationDecision(userId)
  function submit(e: FormEvent) {
    e.preventDefault()
    decide.mutate({ approve, reason: reason.trim() || null }, { onSuccess: onClose })
  }
  return (
    <Modal title={approve ? `Approve ${name}'s documents?` : `Reject ${name}'s documents?`} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <p className="small">
          {approve
            ? 'Only approve after checking the original documents. A rider waiting for verification becomes active and can start riding.'
            : 'They stay off the road until the documents are submitted again.'}
        </p>
        <label htmlFor="verify-reason" className="strong">
          {approve ? 'Note (optional)' : 'What needs fixing'}
        </label>
        <textarea id="verify-reason" value={reason} onChange={(e) => setReason(e.target.value)} rows={3} maxLength={300} required={!approve} />
        {decide.isError && <ErrorBox error={decide.error} />}
        <div className="row nowrap">
          <button type="submit" className={`btn ${approve ? '' : 'danger'}`} disabled={(!approve && !reason.trim()) || decide.isPending}>
            {decide.isPending ? 'Saving…' : approve ? 'Yes, approve' : 'Yes, reject'}
          </button>
          <button type="button" className="btn ghost" onClick={onClose} disabled={decide.isPending}>
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  )
}

type Person = Schemas['AdminUserOut']

/** Onboard an existing customer as a rider: pick the customer (unless given), then their rider details. */
export function OnboardDialog({ person, onClose, onDone }: { person?: Person; onClose: () => void; onDone?: (userId: string) => void }) {
  const [chosen, setChosen] = useState<Person | undefined>(person)
  return (
    <Modal title={chosen ? `Onboard ${chosen.name} as a rider` : 'Onboard a rider'} onClose={onClose}>
      {chosen ? <OnboardForm person={chosen} onCancel={person ? onClose : () => setChosen(undefined)} onDone={onDone ?? onClose} /> : <PickCustomer onPick={setChosen} onCancel={onClose} />}
    </Modal>
  )
}

function PickCustomer({ onPick, onCancel }: { onPick: (p: Person) => void; onCancel: () => void }) {
  const [q, setQ] = useState('')
  const term = q.trim()
  const found = useQuery({
    queryKey: ['admin', 'users', term, 'CUSTOMER'],
    queryFn: async ({ signal }) => unwrap(await api.GET('/api/v1/admin/users', { params: { query: { q: term, role: 'CUSTOMER', limit: 8 } }, signal })),
    enabled: term.length >= 2,
  })
  return (
    <div className="stack">
      <p className="small">Riders are onboarded from an existing customer account: the same login, no duplicate account.</p>
      <label htmlFor="pick-q" className="strong">
        Find the customer
      </label>
      <input id="pick-q" type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name or email" />
      {term.length >= 2 && found.isError && <ErrorBox error={found.error} />}
      {term.length >= 2 && found.data?.length === 0 && <p className="muted small">No customer matches that.</p>}
      <ul className="plain-list stack" aria-label="Customers">
        {found.data?.map((p) => (
          <li key={p.id}>
            <button type="button" className="choice" onClick={() => onPick(p)}>
              <strong>{p.name}</strong> <span className="muted small">{p.email}</span>
            </button>
          </li>
        ))}
      </ul>
      <button type="button" className="btn ghost" onClick={onCancel}>
        Cancel
      </button>
    </div>
  )
}

function OnboardForm({ person, onCancel, onDone }: { person: Person; onCancel: () => void; onDone: (userId: string) => void }) {
  const onboard = useOnboard()
  const [phone, setPhone] = useState('')
  const [vehicle, setVehicle] = useState<'BIKE' | 'BICYCLE'>('BIKE')
  const [bag, setBag] = useState(2)
  const [docType, setDocType] = useState<Schemas['DocumentType']>('DRIVING_LICENCE')
  const [last4, setLast4] = useState('')
  const [plate, setPlate] = useState('')
  const motorbike = vehicle === 'BIKE'
  function submit(e: FormEvent) {
    e.preventDefault()
    onboard.mutate(
      {
        user_id: person.id,
        phone,
        vehicle,
        max_orders: bag,
        document_type: motorbike ? 'DRIVING_LICENCE' : docType,
        document_last4: last4,
        vehicle_number: motorbike ? plate : null,
      },
      { onSuccess: (r) => onDone(r.user_id) },
    )
  }
  return (
    <form className="stack" onSubmit={submit}>
      <p className="small">
        {person.email}. After this they wait for verification: check their original documents, then approve them on the rider's profile.
      </p>
      <label htmlFor="ob-phone" className="strong">
        Mobile number
      </label>
      <input id="ob-phone" type="tel" value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="98765 43210" required autoComplete="off" />
      <fieldset className="stack">
        <legend className="strong">Vehicle</legend>
        <div className="chips">
          {(['BIKE', 'BICYCLE'] as const).map((v) => (
            <button key={v} type="button" className="chip" aria-pressed={vehicle === v} onClick={() => setVehicle(v)}>
              {v === 'BIKE' ? 'Motorbike' : 'Bicycle'}
            </button>
          ))}
        </div>
      </fieldset>
      {motorbike && (
        <>
          <label htmlFor="ob-plate" className="strong">
            Registration number
          </label>
          <input id="ob-plate" value={plate} onChange={(e) => setPlate(e.target.value)} placeholder="CH01AB1234" required autoComplete="off" />
        </>
      )}
      <label htmlFor="ob-bag" className="strong">
        Orders that fit in the bag
      </label>
      <select id="ob-bag" value={bag} onChange={(e) => setBag(Number(e.target.value))}>
        {[1, 2, 3, 4].map((n) => (
          <option key={n} value={n}>
            {n}
          </option>
        ))}
      </select>
      <label htmlFor="ob-doc" className="strong">
        Document checked
      </label>
      <select id="ob-doc" value={motorbike ? 'DRIVING_LICENCE' : docType} onChange={(e) => setDocType(e.target.value as Schemas['DocumentType'])} disabled={motorbike}>
        {Object.entries(DOCUMENT_LABEL).map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </select>
      {motorbike && <p className="muted small">A motorbike rider is verified with a driving licence.</p>}
      <label htmlFor="ob-last4" className="strong">
        Last 4 characters of the document number
      </label>
      <input id="ob-last4" value={last4} onChange={(e) => setLast4(e.target.value)} maxLength={4} minLength={4} required autoComplete="off" />
      <p className="muted small">Only the last 4 are stored, never the full number. Document images need file storage, which isn't set up yet.</p>
      {onboard.isError && <ErrorBox error={onboard.error} />}
      <div className="row nowrap">
        <button type="submit" className="btn" disabled={onboard.isPending}>
          {onboard.isPending ? 'Saving…' : 'Onboard rider'}
        </button>
        <button type="button" className="btn ghost" onClick={onCancel} disabled={onboard.isPending}>
          Back
        </button>
      </div>
    </form>
  )
}
