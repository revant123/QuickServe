import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { ErrorBox, Loading } from '../../components/ui'
import {
  ACTION_LABEL,
  AVAILABILITY_LABEL,
  VERIFICATION_LABEL,
  actionsFor,
  initials,
  useRiderDirectory,
  useRiderSummary,
  type Availability,
  type DirectoryQuery,
  type DirectorySort,
  type Rider,
  type StatusAction,
  type Verification,
} from './api'
import { OnboardDialog, StatusDialog } from './dialogs'

const START: DirectoryQuery = {
  q: '',
  availability: null,
  verification: null,
  demoFleet: null,
  sort: 'joined',
  descending: true,
  page: 1,
  pageSize: 20,
}

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

export function RidersPage() {
  const [query, setQuery] = useState<DirectoryQuery>(START)
  const [text, setText] = useState('')
  const q = useDebounced(text.trim())
  const [onboarding, setOnboarding] = useState(false)
  const navigate = useNavigate()
  // A new search starts at page 1.
  const set = (patch: Partial<DirectoryQuery>) => setQuery((d) => ({ ...d, ...patch, page: patch.page ?? 1 }))
  const effective = { ...query, q }
  const list = useRiderDirectory(effective)

  return (
    <div className="stack">
      <div className="row between">
        <div>
          <h1 className="page-title">Rider Management</h1>
          <p className="muted small">Onboard, verify and manage the people who deliver. Nothing here deletes a rider's history.</p>
        </div>
        <button type="button" className="btn" onClick={() => setOnboarding(true)}>
          Onboard a rider
        </button>
      </div>
      <SummaryCards onPick={(availability) => set({ availability })} active={query.availability} />

      <section className="panel" aria-labelledby="directory-title">
        <div className="panel-body stack">
          <h2 id="directory-title" className="section-title">
            Rider directory
          </h2>
          <div className="toolbar">
            <div className="grow">
              <label htmlFor="rider-q" className="visually-hidden">
                Search riders
              </label>
              <input id="rider-q" type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Name, phone or rider ID (QSR-1001)" />
            </div>
            <label className="field-inline">
              <span>Status</span>
              <select value={query.availability ?? ''} onChange={(e) => set({ availability: (e.target.value || null) as Availability | null })}>
                <option value="">Any</option>
                {Object.entries(AVAILABILITY_LABEL).map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
            <label className="field-inline">
              <span>Verification</span>
              <select value={query.verification ?? ''} onChange={(e) => set({ verification: (e.target.value || null) as Verification | null })}>
                <option value="">Any</option>
                {Object.entries(VERIFICATION_LABEL).map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
            <label className="field-inline">
              <span>Demo fleet</span>
              <select
                value={query.demoFleet === null ? '' : String(query.demoFleet)}
                onChange={(e) => set({ demoFleet: e.target.value === '' ? null : e.target.value === 'true' })}
              >
                <option value="">Include</option>
                <option value="false">Hide</option>
                <option value="true">Only</option>
              </select>
            </label>
          </div>

          {list.isPending ? (
            <Loading label="Loading riders" />
          ) : list.isError ? (
            <ErrorBox error={list.error} onRetry={() => list.refetch()} />
          ) : list.data.items.length === 0 ? (
            <p className="notice">{q || query.availability || query.verification ? 'No rider matches these filters.' : 'No riders yet. Onboard one from a customer account.'}</p>
          ) : (
            <>
              <RiderTable riders={list.data.items} sort={query.sort} descending={query.descending} onSort={(sort, descending) => set({ sort, descending })} />
              <Pager page={list.data.page} size={list.data.page_size} total={list.data.total} onPage={(page) => set({ page })} />
            </>
          )}
        </div>
      </section>
      {onboarding && <OnboardDialog onClose={() => setOnboarding(false)} onDone={(id) => navigate(`/admin/riders/${id}`)} />}
    </div>
  )
}

function SummaryCards({ onPick, active }: { onPick: (a: Availability | null) => void; active: Availability | null }) {
  const s = useRiderSummary()
  if (s.isError) return <ErrorBox error={s.error} onRetry={() => s.refetch()} />
  const d = s.data
  const cards: { label: string; value: number | undefined; filter: Availability | null; tone?: string }[] = [
    { label: 'All riders', value: d?.total, filter: null },
    { label: 'Available', value: d?.available, filter: 'AVAILABLE', tone: 'go' },
    { label: 'On delivery', value: d?.on_delivery, filter: 'ON_DELIVERY', tone: 'busy' },
    { label: 'Offline', value: d?.offline, filter: 'OFFLINE' },
    { label: 'Pending verification', value: d?.pending, filter: 'PENDING', tone: 'warn' },
    { label: 'Suspended', value: d?.suspended, filter: 'SUSPENDED', tone: 'stop' },
  ]
  return (
    <div className="stat-cards" role="group" aria-label="Riders by status (tap to filter)">
      {cards.map((c) => (
        <button key={c.label} type="button" className={`stat-card ${c.tone ?? ''}`} aria-pressed={active === c.filter} onClick={() => onPick(c.filter)}>
          <span className="stat-value">{c.value ?? '–'}</span>
          <span className="stat-label">{c.label}</span>
        </button>
      ))}
    </div>
  )
}

const COLUMNS: { label: string; sort?: DirectorySort; numeric?: boolean }[] = [
  { label: 'Rider', sort: 'name' },
  { label: 'Rider ID', sort: 'rider_id' },
  { label: 'Phone' },
  { label: 'Rating', sort: 'rating', numeric: true },
  { label: 'Total', sort: 'total_deliveries', numeric: true },
  { label: 'Completed', sort: 'completed_deliveries', numeric: true },
  { label: 'Cancelled', sort: 'cancelled_deliveries', numeric: true },
  { label: 'Status' },
  { label: 'Verification' },
  { label: 'Actions' },
]

function RiderTable({
  riders,
  sort,
  descending,
  onSort,
}: {
  riders: Rider[]
  sort: DirectorySort
  descending: boolean
  onSort: (sort: DirectorySort, descending: boolean) => void
}) {
  const [dialog, setDialog] = useState<{ rider: Rider; action: StatusAction } | null>(null)
  return (
    <div className="table-scroll">
      <table className="data-table">
        <caption className="visually-hidden">Riders. Column headers with arrows sort the table.</caption>
        <thead>
          <tr>
            {COLUMNS.map((c) => {
              const on = c.sort === sort
              return (
                <th key={c.label} scope="col" className={c.numeric ? 'num' : undefined} aria-sort={on ? (descending ? 'descending' : 'ascending') : undefined}>
                  {c.sort ? (
                    <button type="button" className="sort-btn" onClick={() => onSort(c.sort!, on ? !descending : c.numeric ?? false)}>
                      {c.label} <span aria-hidden="true">{on ? (descending ? '▼' : '▲') : '↕'}</span>
                    </button>
                  ) : (
                    c.label
                  )}
                </th>
              )
            })}
          </tr>
        </thead>
        <tbody>
          {riders.map((r) => {
            const quick = actionsFor(r)[0]
            return (
              <tr key={r.user_id}>
                <td>
                  <div className="who">
                    <span className="avatar" aria-hidden="true">
                      {initials(r.name)}
                    </span>
                    <div>
                      <Link to={`/admin/riders/${r.user_id}`} className="strong">
                        {r.name}
                      </Link>
                      {r.is_demo_fleet && <span className="tag soft"> Demo fleet</span>}
                    </div>
                  </div>
                </td>
                <td className="mono">{r.rider_code}</td>
                <td className="mono">{r.phone ?? '—'}</td>
                <td>{r.rating_avg ? `${r.rating_avg}★ (${r.rating_count})` : <span className="muted">No ratings</span>}</td>
                <td className="num">{r.total_deliveries}</td>
                <td className="num">{r.completed_deliveries}</td>
                <td className="num">{r.cancelled_deliveries}</td>
                <td>
                  <span className={`badge av-${r.availability}`}>{AVAILABILITY_LABEL[r.availability]}</span>
                  {r.on_delivery && r.availability !== 'ON_DELIVERY' && <span className="muted small"> · finishing a trip</span>}
                </td>
                <td>
                  <span className={`badge ver-${r.verification_status}`}>{VERIFICATION_LABEL[r.verification_status]}</span>
                </td>
                <td>
                  <div className="row nowrap">
                    <Link to={`/admin/riders/${r.user_id}`} className="btn ghost small-btn">
                      View
                    </Link>
                    {r.verification_status === 'PENDING' ? (
                      <Link to={`/admin/riders/${r.user_id}`} className="btn small-btn">
                        Verify
                      </Link>
                    ) : (
                      quick && (
                        <button type="button" className={`btn small-btn ${quick === 'SUSPEND' || quick === 'DEACTIVATE' ? 'ghost danger' : ''}`} onClick={() => setDialog({ rider: r, action: quick })}>
                          {ACTION_LABEL[quick]}
                        </button>
                      )
                    )}
                  </div>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {dialog && <StatusDialog userId={dialog.rider.user_id} name={dialog.rider.name} action={dialog.action} onClose={() => setDialog(null)} />}
    </div>
  )
}

function Pager({ page, size, total, onPage }: { page: number; size: number; total: number; onPage: (p: number) => void }) {
  const pages = Math.max(1, Math.ceil(total / size))
  const from = total === 0 ? 0 : (page - 1) * size + 1
  const to = Math.min(total, page * size)
  return (
    <nav className="row between" aria-label="Pages">
      <span className="muted small" aria-live="polite">
        {from}–{to} of {total}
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
