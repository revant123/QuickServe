import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { ErrorBox, Loading } from '../../components/ui'
import { Modal } from '../riders/dialogs'
import { useAssign, useOwners, useReassign, useSetPrimary, useStores, type OwnerRow, type StoreRow } from './api'
import { Pager, StatusBadge } from './parts'

type Who = Pick<OwnerRow, 'user_id' | 'name'>

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

/** Pick an active store owner (searchable). */
function OwnerPicker({ value, onChange, exclude, label }: { value: Who | null; onChange: (o: Who | null) => void; exclude?: string; label: string }) {
  const [text, setText] = useState('')
  const q = useDebounced(text.trim())
  const found = useOwners({ q, status: 'ACTIVE', sort: 'name', page: 1 }, 8)
  if (value)
    return (
      <p className="row">
        <span>
          {label}: <strong>{value.name}</strong>
        </span>
        <button type="button" className="link-btn small" onClick={() => onChange(null)}>
          Change
        </button>
      </p>
    )
  return (
    <div className="stack">
      <label htmlFor="pick-owner" className="strong">
        {label}
      </label>
      <input id="pick-owner" type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Search active store owners" />
      {found.data && (
        <ul className="plain-list">
          {found.data.items
            .filter((o) => o.user_id !== exclude)
            .map((o) => (
              <li key={o.user_id}>
                <button type="button" className="link-btn" onClick={() => onChange(o)}>
                  {o.name} <span className="mono muted">{o.owner_code}</span> · {o.stores} store{o.stores === 1 ? '' : 's'}
                </button>
              </li>
            ))}
          {found.data.items.length === 0 && <li className="muted small">No active store owner matches.</li>}
        </ul>
      )}
    </div>
  )
}

/** Store assignment: choose a manager, tick stores, assign; manage each store's managers. */
export function StoreAssignmentPage() {
  const [params] = useSearchParams()
  const [manager, setManager] = useState<Who | null>(null)
  const [text, setText] = useState('')
  const q = useDebounced(text.trim())
  const [attentionOnly, setAttentionOnly] = useState(params.get('attention') === '1')
  const [page, setPage] = useState(1)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [asPrimary, setAsPrimary] = useState(false)
  const stores = useStores({ q, attentionOnly, page })
  const assign = useAssign()
  const [moving, setMoving] = useState<{ store: StoreRow; from: Who } | null>(null)
  const setPrimary = useSetPrimary()

  function toggle(id: string) {
    setPicked((s) => {
      const next = new Set(s)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  return (
    <div className="stack">
      <Link to="/admin/store-owners" className="small">
        ← Store Manager Management
      </Link>
      <div>
        <h1 className="page-title">Store assignment</h1>
        <p className="muted small">
          A store owner reaches only the stores assigned here. Each store has exactly one primary manager (the first one assigned, unless you choose otherwise); additional
          managers have the same powers over that store. Every change is recorded.
        </p>
      </div>

      <section className="panel" aria-labelledby="assign-title">
        <div className="panel-body stack">
          <h2 id="assign-title" className="section-title">
            1. Choose a store owner
          </h2>
          <OwnerPicker value={manager} onChange={setManager} label="Store owner" />
          <h2 className="section-title">2. Tick stores, then assign</h2>
          <div className="toolbar">
            <div className="grow">
              <label htmlFor="store-q" className="visually-hidden">
                Search stores
              </label>
              <input id="store-q" type="search" value={text} onChange={(e) => (setText(e.target.value), setPage(1))} placeholder="Store name or address" />
            </div>
            <label className="check-row">
              <input type="checkbox" checked={attentionOnly} onChange={(e) => (setAttentionOnly(e.target.checked), setPage(1))} />
              Only stores needing a manager
            </label>
          </div>
          {stores.isPending ? (
            <Loading label="Loading stores" />
          ) : stores.isError ? (
            <ErrorBox error={stores.error} onRetry={() => stores.refetch()} />
          ) : stores.data.items.length === 0 ? (
            <p className="notice">{attentionOnly ? 'Every store has an active primary manager.' : 'No store matches.'}</p>
          ) : (
            <>
              <ul className="plain-list stack">
                {stores.data.items.map((s) => (
                  <li key={s.store_id} className={`review-card ${s.needs_attention ? 'attention' : ''}`}>
                    <div className="row between">
                      <label className="check-row">
                        <input type="checkbox" checked={picked.has(s.store_id)} onChange={() => toggle(s.store_id)} aria-label={`Select ${s.name}`} />
                        <strong>{s.name}</strong>
                        {!s.is_open && <span className="tag soft">Not accepting orders</span>}
                        {s.needs_attention && <span className="badge own-SUSPENDED">{s.managers.length === 0 ? 'No manager' : 'No active primary'}</span>}
                      </label>
                      <span className="muted small">{s.address}</span>
                    </div>
                    {s.managers.length > 0 && (
                      <ul className="plain-list small manager-list">
                        {s.managers.map((m) => (
                          <li key={m.user_id} className="row between">
                            <span>
                              <Link to={`/admin/store-owners/${m.user_id}`}>{m.name}</Link> <span className="mono muted">{m.owner_code}</span>{' '}
                              {m.is_primary ? <span className="badge own-ACTIVE">Primary</span> : <span className="tag soft">Additional</span>}{' '}
                              {m.account_status !== 'ACTIVE' && <StatusBadge s={m.account_status} />}
                            </span>
                            <span className="row nowrap">
                              {!m.is_primary && m.account_status === 'ACTIVE' && (
                                <button
                                  type="button"
                                  className="btn ghost small-btn"
                                  disabled={setPrimary.isPending}
                                  onClick={() => setPrimary.mutate({ storeId: s.store_id, managerId: m.user_id })}
                                >
                                  Make primary
                                </button>
                              )}
                              <button type="button" className="btn ghost small-btn" onClick={() => setMoving({ store: s, from: m })}>
                                Reassign
                              </button>
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </li>
                ))}
              </ul>
              <Pager page={stores.data.page} size={stores.data.page_size} total={stores.data.total} onPage={setPage} />
            </>
          )}
          {setPrimary.isError && <ErrorBox error={setPrimary.error} />}
          <div className="sticky-actions row">
            <label className="check-row">
              <input type="checkbox" checked={asPrimary} onChange={(e) => setAsPrimary(e.target.checked)} />
              Make them the primary manager (the current primary becomes additional)
            </label>
            <button
              type="button"
              className="btn"
              disabled={!manager || picked.size === 0 || assign.isPending}
              onClick={() =>
                manager &&
                assign.mutate({ userId: manager.user_id, storeIds: [...picked], asPrimary }, { onSuccess: () => setPicked(new Set()) })
              }
            >
              {assign.isPending ? 'Assigning…' : `Assign ${picked.size || ''} store${picked.size === 1 ? '' : 's'}${manager ? ` to ${manager.name}` : ''}`}
            </button>
          </div>
          {assign.isError && <ErrorBox error={assign.error} />}
          {assign.isSuccess && (
            <p className="notice" role="status">
              Assigned. <Link to={`/admin/store-owners/${assign.data.user_id}`}>Open {assign.data.name}'s profile</Link>
            </p>
          )}
        </div>
      </section>
      {moving && <ReassignDialog storeId={moving.store.store_id} storeName={moving.store.name} from={moving.from} onClose={() => setMoving(null)} />}
    </div>
  )
}

/** Assign stores to one owner (from their profile). */
export function AssignDialog({ owner, onClose }: { owner: Who; onClose: () => void }) {
  const [text, setText] = useState('')
  const q = useDebounced(text.trim())
  const stores = useStores({ q, attentionOnly: false, page: 1 })
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [asPrimary, setAsPrimary] = useState(false)
  const assign = useAssign()
  const available = (stores.data?.items ?? []).filter((s) => !s.managers.some((m) => m.user_id === owner.user_id))
  return (
    <Modal title={`Assign stores to ${owner.name}`} onClose={onClose}>
      <div className="stack">
        <input type="search" aria-label="Search stores" value={text} onChange={(e) => setText(e.target.value)} placeholder="Store name or address" />
        {stores.isPending ? (
          <Loading label="Loading stores" />
        ) : available.length === 0 ? (
          <p className="muted small">No other store matches.</p>
        ) : (
          <ul className="plain-list pick-list">
            {available.map((s) => (
              <li key={s.store_id}>
                <label className="check-row">
                  <input
                    type="checkbox"
                    checked={picked.has(s.store_id)}
                    onChange={() =>
                      setPicked((p) => {
                        const n = new Set(p)
                        if (n.has(s.store_id)) n.delete(s.store_id)
                        else n.add(s.store_id)
                        return n
                      })
                    }
                  />
                  {s.name} <span className="muted small">{s.managers.find((m) => m.is_primary)?.name ?? 'no manager yet'}</span>
                </label>
              </li>
            ))}
          </ul>
        )}
        <label className="check-row">
          <input type="checkbox" checked={asPrimary} onChange={(e) => setAsPrimary(e.target.checked)} />
          Make {owner.name} the primary manager of these stores
        </label>
        <p className="muted small">A store with no manager yet always gets its first one as primary.</p>
        {assign.isError && <ErrorBox error={assign.error} />}
        <div className="row nowrap">
          <button
            type="button"
            className="btn"
            disabled={picked.size === 0 || assign.isPending}
            onClick={() => assign.mutate({ userId: owner.user_id, storeIds: [...picked], asPrimary }, { onSuccess: onClose })}
          >
            {assign.isPending ? 'Assigning…' : `Assign ${picked.size} store${picked.size === 1 ? '' : 's'}`}
          </button>
          <button type="button" className="btn ghost" onClick={onClose}>
            Cancel
          </button>
        </div>
      </div>
    </Modal>
  )
}

/** Move a store from one owner to another in one step. */
export function ReassignDialog({ storeId, storeName, from, onClose }: { storeId: string; storeName: string; from: Who; onClose: () => void }) {
  const [to, setTo] = useState<Who | null>(null)
  const reassign = useReassign()
  return (
    <Modal title={`Reassign ${storeName}`} onClose={onClose}>
      <div className="stack">
        <p className="small">
          {from.name} loses access to {storeName}; the new store owner takes their place (primary stays primary). Both are recorded in the history.
        </p>
        <OwnerPicker value={to} onChange={setTo} exclude={from.user_id} label="Hand it to" />
        {reassign.isError && <ErrorBox error={reassign.error} />}
        <div className="row nowrap">
          <button
            type="button"
            className="btn"
            disabled={!to || reassign.isPending}
            onClick={() => to && reassign.mutate({ storeId, fromId: from.user_id, toId: to.user_id }, { onSuccess: onClose })}
          >
            {reassign.isPending ? 'Reassigning…' : to ? `Reassign to ${to.name}` : 'Reassign'}
          </button>
          <button type="button" className="btn ghost" onClick={onClose}>
            Cancel
          </button>
        </div>
      </div>
    </Modal>
  )
}
