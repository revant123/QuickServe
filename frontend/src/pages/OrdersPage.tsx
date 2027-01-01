import { Link } from 'react-router'
import { AssistantPanel } from '../ai/AssistantPanel'
import { useMyOrders } from '../api/queries'
import { useAuth } from '../auth/AuthProvider'
import { useLocationPlace } from '../location/location'
import { ErrorBox, Loading, TopBar } from '../components/ui'
import { rupees } from '../lib/money'
import { STATUS_LABEL } from '../lib/status'

export function OrdersPage() {
  const { loggedIn } = useAuth()
  const orders = useMyOrders(loggedIn)
  // Food questions need a delivery point: the same one the home page uses.
  const { place } = useLocationPlace()
  return (
    <div className="page narrow">
      <TopBar title="My orders" back={false} />
      <main className="stack">
        {loggedIn && (
          <div className="row assistant-cta">
            <AssistantPanel
              assistant="general"
              title="Ask QuickServe"
              buttonLabel="Ask QuickServe"
              buttonClass="btn ghost"
              intro="Ask about an order, or find something to eat. Your question goes to the right helper."
              starters={['Where is my latest order?', 'Something for two under ₹400?']}
              place={{ lat: place.lat, lng: place.lng, label: place.label }}
            />
          </div>
        )}
        {orders.isPending && <Loading label="Loading your orders" />}
        {orders.isError && <ErrorBox error={orders.error} onRetry={() => orders.refetch()} />}
        {orders.data?.length === 0 && (
          <div className="center stack">
            <p className="empty">No orders yet.</p>
            <Link to="/" className="btn">
              Order something
            </Link>
          </div>
        )}
        <ul className="plain-list">
          {orders.data?.map((o) => (
            <li key={o.id}>
              <Link to={`/orders/${o.id}`} className="order-row">
                <div>
                  <strong>{o.restaurant_name}</strong>
                  <span className="muted small">
                    {new Date(o.created_at).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' })} · {o.item_count} item
                    {o.item_count === 1 ? '' : 's'}
                  </span>
                  {/* ?? []: an API from before this field may still be live for a minute during a deploy */}
                  <span className="muted small">{(o.items ?? []).map((i) => `${i.quantity} × ${i.name}`).join(', ')}</span>
                </div>
                <div className="right">
                  <strong>{rupees(o.grand_total)}</strong>
                  <span className={`status s-${o.status.toLowerCase()}`}>{STATUS_LABEL[o.status]}</span>
                </div>
              </Link>
            </li>
          ))}
        </ul>
      </main>
    </div>
  )
}
