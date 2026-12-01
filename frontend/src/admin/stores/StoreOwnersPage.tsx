import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { ErrorBox, Loading } from '../../components/ui'
import { STATUS_LABEL, day, useOwnerSummary, useOwners, type OwnerQuery, type OwnerSort, type OwnerStatus } from './api'
import { AddOwnerDialog, OwnerAvatar, Pager, StatusBadge } from './parts'

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

/** Store Manager Management: the directory of store owners (= store managers). */
export function StoreOwnersPage() {
  const [f, setF] = useState<OwnerQuery>({ q: '', status: null, sort: 'name', page: 1 })
  const [text, setText] = useState('')
  const q = useDebounced(text.trim())
  const [adding, setAdding] = useState(false)
  const set = (patch: Partial<OwnerQuery>) => setF((d) => ({ ...d, ...patch, page: patch.page ?? 1 }))
  const list = useOwners({ ...f, q })

  return (
    <div className="stack">
      <div className="row between">
        <div>
          <h1 className="page-title">Store Manager Management</h1>
          <p className="muted small">
            Store owners and managers are one role: the people who run one or more stores. Each store has one primary manager; others are additional. Nothing here deletes
            history.
          </p>
        </div>
        <div className="row nowrap">
          <Link to="/admin/store-owners/assign" className="btn ghost">
            Store assignment
          </Link>
          <button type="button" className="btn" onClick={() => setAdding(true)}>
            Add a store owner
          </button>
        </div>
      </div>
      <Summary onPick={(status) => set({ status })} active={f.status} />

      <section className="panel" aria-labelledby="owners-title">
        <div className="panel-body stack">
          <h2 id="owners-title" className="section-title">
            Store owners
          </h2>
          <div className="toolbar">
            <div className="grow">
              <label htmlFor="owner-q" className="visually-hidden">
                Search store owners
              </label>
              <input id="owner-q" type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Name, email, phone or owner ID (QSO-1001)" />
            </div>
            <label className="field-inline">
              <span>Status</span>
              <select value={f.status ?? ''} onChange={(e) => set({ status: (e.target.value || null) as OwnerStatus | null })}>
                <option value="">Any</option>
                {Object.entries(STATUS_LABEL).map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
            <label className="field-inline">
              <span>Sort</span>
              <select value={f.sort} onChange={(e) => set({ sort: e.target.value as OwnerSort })}>
                <option value="name">Name</option>
                <option value="newest">Newest</option>
                <option value="stores">Most stores</option>
              </select>
            </label>
          </div>
          {list.isPending ? (
            <Loading label="Loading store owners" />
          ) : list.isError ? (
            <ErrorBox error={list.error} onRetry={() => list.refetch()} />
          ) : list.data.items.length === 0 ? (
            <p className="notice">{q || f.status ? 'No store owner matches these filters.' : 'No store owners yet. Add one, or convert a customer.'}</p>
          ) : (
            <>
              <div className="table-scroll">
                <table className="data-table">
                  <caption className="visually-hidden">Store owners</caption>
                  <thead>
                    <tr>
                      <th scope="col">Owner</th>
                      <th scope="col">Owner ID</th>
                      <th scope="col">Email</th>
                      <th scope="col">Phone</th>
                      <th scope="col" className="num">
                        Stores
                      </th>
                      <th scope="col">Status</th>
                      <th scope="col">Since</th>
                    </tr>
                  </thead>
                  <tbody>
                    {list.data.items.map((o) => (
                      <tr key={o.user_id}>
                        <th scope="row">
                          <span className="row nowrap">
                            <OwnerAvatar userId={o.user_id} name={o.name} has={o.has_avatar} />
                            <Link to={`/admin/store-owners/${o.user_id}`}>{o.name}</Link>
                          </span>
                        </th>
                        <td className="mono">{o.owner_code}</td>
                        <td>{o.email}</td>
                        <td>{o.phone ?? '—'}</td>
                        <td className="num">
                          {o.stores}
                          {o.primary_stores > 0 && <span className="muted small"> ({o.primary_stores} primary)</span>}
                        </td>
                        <td>
                          <StatusBadge s={o.account_status} />
                        </td>
                        <td>{day(o.created_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <Pager page={list.data.page} size={list.data.page_size} total={list.data.total} onPage={(page) => set({ page })} />
            </>
          )}
        </div>
      </section>
      {adding && <AddOwnerDialog onClose={() => setAdding(false)} />}
    </div>
  )
}

function Summary({ onPick, active }: { onPick: (s: OwnerStatus | null) => void; active: OwnerStatus | null }) {
  const s = useOwnerSummary()
  if (s.isError) return <ErrorBox error={s.error} onRetry={() => s.refetch()} />
  const d = s.data
  const cards: { label: string; value?: number; filter: OwnerStatus | null; tone?: string }[] = [
    { label: 'All store owners', value: d?.owners, filter: null },
    { label: 'Active', value: d?.active, filter: 'ACTIVE', tone: 'go' },
    { label: 'Suspended', value: d?.suspended, filter: 'SUSPENDED', tone: 'warn' },
    { label: 'Deactivated', value: d?.deactivated, filter: 'DEACTIVATED', tone: 'stop' },
  ]
  return (
    <>
      <div className="stat-cards" role="group" aria-label="Store owners by status (tap to filter)">
        {cards.map((c) => (
          <button key={c.label} type="button" className={`stat-card ${c.tone ?? ''}`} aria-pressed={active === c.filter} onClick={() => onPick(c.filter)}>
            <span className="stat-value">{c.value ?? '–'}</span>
            <span className="stat-label">{c.label}</span>
          </button>
        ))}
        <Link to="/admin/store-owners/assign?attention=1" className="stat-card warn">
          <span className="stat-value">{d?.stores_without_active_primary ?? '–'}</span>
          <span className="stat-label">Stores needing a manager (of {d?.stores ?? '–'})</span>
        </Link>
      </div>
    </>
  )
}
