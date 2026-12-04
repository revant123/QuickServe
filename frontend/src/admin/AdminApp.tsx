import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Suspense, useEffect, useState } from 'react'
import { NavLink, Outlet } from 'react-router'
import { api, unwrap, type Schemas } from '../api/client'
import { useAuth } from '../auth/AuthProvider'
import { RequireRole } from '../auth/RequireRole'
import { ErrorBox, Loading } from '../components/ui'
import { ArtDefs, RegionStrip } from '../theme/Art'
import { useOpenReportCount } from './riders/api'
import { OnboardDialog } from './riders/dialogs'
import { useOpenAlertCount } from './tracking/api'

type Person = Schemas['AdminUserOut']
type Role = Schemas['Role']

const ROLE_LABEL: Record<Role, string> = {
  CUSTOMER: 'Customer',
  RIDER: 'Rider',
  STORE_OWNER: 'Store owner',
  ADMIN: 'Admin',
}

const FILTERS: { label: string; role: Role | null }[] = [
  { label: 'Everyone', role: null },
  { label: 'Customers', role: 'CUSTOMER' },
  { label: 'Riders', role: 'RIDER' },
  { label: 'Store owners', role: 'STORE_OWNER' },
  { label: 'Admins', role: 'ADMIN' },
]

const SECTIONS: { to: string; label: string; badge?: 'reports' | 'alerts' }[] = [
  { to: '/admin/assistant', label: 'Operations assistant' },
  { to: '/admin/riders', label: 'Rider Management' },
  { to: '/admin/store-owners', label: 'Store Manager Management' },
  { to: '/admin/tracking', label: 'Live tracking' },
  { to: '/admin/alerts', label: 'Alerts', badge: 'alerts' },
  { to: '/admin/reports', label: 'Rider reports', badge: 'reports' },
  { to: '/admin/requests', label: 'Requests' },
  { to: '/admin/people', label: 'People' },
]

/** The admin area: a sidebar (a row of tabs on a phone) and the chosen section. */
export function AdminApp() {
  const { user, logout } = useAuth()
  return (
    <div className="app admin">
      <ArtDefs />
      <RequireRole role="ADMIN">
        <header className="partner-header">
          <div className="partner-header-row">
            <div className="grow">
              <p className="eyebrow">QuickServe Admin</p>
              <h1 className="partner-name">{user?.name}</h1>
            </div>
            <button type="button" className="link-btn small" onClick={() => void logout()}>
              Log out
            </button>
          </div>
          <RegionStrip region="plain" height={10} />
        </header>
        <div className="admin-body">
          <nav className="admin-nav" aria-label="Admin sections">
            {SECTIONS.map((s) => (
              <NavLink key={s.to} to={s.to} className={({ isActive }) => `admin-nav-link ${isActive ? 'active' : ''}`}>
                {s.label}
                {s.badge === 'reports' && <OpenReports />}
                {s.badge === 'alerts' && <OpenAlerts />}
              </NavLink>
            ))}
          </nav>
          <div className="admin-main">
            <Suspense fallback={<Loading />}>
              <Outlet />
            </Suspense>
          </div>
        </div>
      </RequireRole>
    </div>
  )
}

/** How many reports need attention, on the sidebar. */
function OpenReports() {
  const n = useOpenReportCount()
  return n > 0 ? (
    <span className="nav-badge" aria-label={`${n} open`}>
      {n}
    </span>
  ) : null
}

/** How many alerts need attention, on the sidebar. */
function OpenAlerts() {
  const n = useOpenAlertCount()
  return n > 0 ? (
    <span className="nav-badge" aria-label={`${n} open`}>
      {n}
    </span>
  ) : null
}

/** Wait until typing pauses, so each keystroke isn't a request. */
function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = useState(value)
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms)
    return () => clearTimeout(t)
  }, [value, ms])
  return v
}

export function PeoplePage() {
  const [text, setText] = useState('')
  const [role, setRole] = useState<Role | null>(null)
  const q = useDebounced(text.trim())
  const people = useQuery({
    queryKey: ['admin', 'users', q, role],
    queryFn: async ({ signal }) =>
      unwrap(await api.GET('/api/v1/admin/users', { params: { query: { q: q || undefined, role: role ?? undefined, limit: 50 } }, signal })),
    placeholderData: keepPreviousData,
  })

  return (
    <main className="stack">
      <section className="panel" aria-labelledby="people-title">
        <div className="panel-body stack">
          <h2 id="people-title" className="section-title">
            People
          </h2>
          <p className="muted small">
            Every account. Make a customer a delivery rider (they're onboarded and verified first), or a rider a customer again. Changes apply the next time they use the app.
          </p>
          <div className="search-box">
            <label htmlFor="people-q" className="visually-hidden">
              Search by name or email
            </label>
            <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#6E1423" strokeWidth="2" strokeLinecap="round">
              <circle cx="11" cy="11" r="7" />
              <path d="M20 20l-3.5-3.5" />
            </svg>
            <input id="people-q" type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Name or email" />
          </div>
          <div className="chips" role="group" aria-label="Show">
            {FILTERS.map((f) => (
              <button key={f.label} type="button" className="chip" aria-pressed={role === f.role} onClick={() => setRole(f.role)}>
                {f.label}
              </button>
            ))}
          </div>
        </div>
      </section>
      {people.isPending ? (
        <Loading label="Finding people" />
      ) : people.isError ? (
        <ErrorBox error={people.error} onRetry={() => people.refetch()} />
      ) : people.data.length === 0 ? (
        <p className="notice">No one matches that.</p>
      ) : (
        <ul className="plain-list stack" aria-label="People">
          {people.data.map((p) => (
            <PersonRow key={p.id} person={p} />
          ))}
        </ul>
      )}
    </main>
  )
}

function PersonRow({ person }: { person: Person }) {
  const { user } = useAuth()
  const queryClient = useQueryClient()
  const [confirming, setConfirming] = useState(false)
  const [onboarding, setOnboarding] = useState(false)
  const to: 'RIDER' | 'CUSTOMER' | null = person.role === 'CUSTOMER' ? 'RIDER' : person.role === 'RIDER' ? 'CUSTOMER' : null
  const change = useMutation({
    mutationFn: async (role: 'RIDER' | 'CUSTOMER') =>
      unwrap(await api.PATCH('/api/v1/admin/users/{user_id}/role', { params: { path: { user_id: person.id } }, body: { role } })),
    onSuccess: () => {
      setConfirming(false)
      void queryClient.invalidateQueries({ queryKey: ['admin', 'users'] })
    },
  })
  const self = user?.id === person.id
  const first = person.name.split(' ')[0]
  return (
    <li className="panel">
      <div className="panel-body stack">
        <div className="row between nowrap">
          <div className="grow">
            <strong>{person.name}</strong>
            <p className="muted small">{person.email}</p>
          </div>
          <span className="status-chip">
            {ROLE_LABEL[person.role]}
            {person.rider_online ? ' · online' : ''}
          </span>
        </div>
        {change.isError && <ErrorBox error={change.error} />}
        {to && !self && !confirming && (
          <button type="button" className="btn ghost" onClick={() => (to === 'RIDER' ? setOnboarding(true) : setConfirming(true))}>
            {to === 'RIDER' ? 'Make rider' : 'Make customer'}
          </button>
        )}
        {onboarding && <OnboardDialog person={person} onClose={() => setOnboarding(false)} />}
        {to && confirming && (
          <div className="stack" role="group" aria-label={`Confirm change for ${person.name}`}>
            <p className="small">
              {to === 'RIDER'
                ? `Make ${first} a delivery rider? They'll get the rider app instead of ordering food. They choose where they are when they go online.`
                : `Make ${first} a customer again? They'll be taken offline and get the ordering app.`}
            </p>
            <div className="row nowrap">
              <button type="button" className="btn" onClick={() => change.mutate(to)} disabled={change.isPending}>
                {change.isPending ? 'Saving…' : to === 'RIDER' ? 'Yes, make rider' : 'Yes, make customer'}
              </button>
              <button type="button" className="btn ghost" onClick={() => setConfirming(false)} disabled={change.isPending}>
                Cancel
              </button>
            </div>
          </div>
        )}
      </div>
    </li>
  )
}
