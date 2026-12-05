import { lazy, Suspense } from 'react'
import { Navigate, Outlet, Route, Routes, useLocation } from 'react-router'
import { useAuth } from './auth/AuthProvider'
import { homeFor } from './auth/RequireRole'
import { DESKTOP, useMediaQuery } from './lib/media'
import { RequireAuth } from './auth/RequireAuth'
import { BottomNav, Loading } from './components/ui'
import { HomePage } from './pages/HomePage'
import { RestaurantPage } from './pages/RestaurantPage'
import { SearchPage } from './pages/SearchPage'
import { ArtDefs } from './theme/Art'

// Browsing screens load with the app. Checkout, orders and login are fetched
// the first time someone opens them, so the first visit downloads less.
const CartPage = lazy(() => import('./pages/CartPage').then((m) => ({ default: m.CartPage })))
const CheckoutPage = lazy(() => import('./pages/CheckoutPage').then((m) => ({ default: m.CheckoutPage })))
const OrderPage = lazy(() => import('./pages/OrderPage').then((m) => ({ default: m.OrderPage })))
const OrdersPage = lazy(() => import('./pages/OrdersPage').then((m) => ({ default: m.OrdersPage })))
const LoginPage = lazy(() => import('./pages/AuthPages').then((m) => ({ default: m.LoginPage })))
const RegisterPage = lazy(() => import('./pages/AuthPages').then((m) => ({ default: m.RegisterPage })))
const ProfilePage = lazy(() => import('./pages/AuthPages').then((m) => ({ default: m.ProfilePage })))
// Phase 14: the partner and rider apps are separate downloads. A customer never
// fetches their code, and they never fetch the customer's checkout.
const PartnerApp = lazy(() => import('./partner/PartnerApp').then((m) => ({ default: m.PartnerApp })))
const OrdersBoard = lazy(() => import('./partner/OrdersBoard').then((m) => ({ default: m.OrdersBoard })))
const MenuManager = lazy(() => import('./partner/MenuManager').then((m) => ({ default: m.MenuManager })))
const SalesPage = lazy(() => import('./partner/SalesPage').then((m) => ({ default: m.SalesPage })))
const OffersPage = lazy(() => import('./partner/OffersPage').then((m) => ({ default: m.OffersPage })))
const InsightsPage = lazy(() => import('./partner/InsightsPage').then((m) => ({ default: m.InsightsPage })))
const RiderApp = lazy(() => import('./rider/RiderApp').then((m) => ({ default: m.RiderApp })))
const RiderHome = lazy(() => import('./rider/RiderApp').then((m) => ({ default: m.RiderHome })))
const EarningsPage = lazy(() => import('./rider/RiderApp').then((m) => ({ default: m.EarningsPage })))
// The admin area: only admins ever download it.
const AdminApp = lazy(() => import('./admin/AdminApp').then((m) => ({ default: m.AdminApp })))
const PeoplePage = lazy(() => import('./admin/AdminApp').then((m) => ({ default: m.PeoplePage })))
const RidersPage = lazy(() => import('./admin/riders/RidersPage').then((m) => ({ default: m.RidersPage })))
const ReportsPage = lazy(() => import('./admin/riders/reviews').then((m) => ({ default: m.ReportsPage })))
const LiveTrackingPage = lazy(() => import('./admin/tracking/LiveTrackingPage').then((m) => ({ default: m.LiveTrackingPage })))
const AlertsPage = lazy(() => import('./admin/tracking/AlertsPage').then((m) => ({ default: m.AlertsPage })))
const StoreOwnersPage = lazy(() => import('./admin/stores/StoreOwnersPage').then((m) => ({ default: m.StoreOwnersPage })))
const StoreOwnerProfilePage = lazy(() => import('./admin/stores/StoreOwnerProfilePage').then((m) => ({ default: m.StoreOwnerProfilePage })))
const StoreAssignmentPage = lazy(() => import('./admin/stores/StoreAssignmentPage').then((m) => ({ default: m.StoreAssignmentPage })))
const RequestsPage = lazy(() => import('./admin/requests/RequestsPage').then((m) => ({ default: m.RequestsPage })))
const AssistantPage = lazy(() => import('./admin/assistant/AssistantPage').then((m) => ({ default: m.AssistantPage })))
const RiderProfilePage = lazy(() => import('./admin/riders/RiderProfilePage').then((m) => ({ default: m.RiderProfilePage })))
const NotFoundPage = lazy(() => import('./pages/NotFoundPage').then((m) => ({ default: m.NotFoundPage })))

/**
 * On a phone the menu, cart and checkout hide the bottom tabs: they would sit
 * on top of the cart bar (on checkout, the "Place order" button). On a desktop
 * the tabs are a side rail that costs no vertical space.
 */
export function bottomNavVisible(pathname: string, wide: boolean): boolean {
  return wide || !(pathname.startsWith('/r/') || pathname === '/cart' || pathname === '/checkout')
}

function Shell() {
  const { pathname } = useLocation()
  const { user } = useAuth()
  const wide = useMediaQuery(DESKTOP)
  // Restaurant partners and riders have their own apps, as on Zomato and Swiggy.
  const home = homeFor(user?.role)
  if (home !== '/') return <Navigate to={home} replace />
  const showNav = bottomNavVisible(pathname, wide)
  return (
    <div className="app">
      <ArtDefs />
      <Suspense fallback={<Loading />}>
        <Outlet />
      </Suspense>
      {showNav && <BottomNav />}
    </div>
  )
}

export function App() {
  return (
    <Routes>
      <Route
        path="partner"
        element={
          <Suspense fallback={<Loading />}>
            <PartnerApp />
          </Suspense>
        }
      >
        <Route index element={<OrdersBoard />} />
        <Route path="menu" element={<MenuManager />} />
        <Route path="sales" element={<SalesPage />} />
        <Route path="offers" element={<OffersPage />} />
        <Route path="insights" element={<InsightsPage />} />
      </Route>
      <Route
        path="admin"
        element={
          <Suspense fallback={<Loading />}>
            <AdminApp />
          </Suspense>
        }
      >
        <Route index element={<Navigate to="riders" replace />} />
        <Route path="assistant" element={<AssistantPage />} />
        <Route path="riders" element={<RidersPage />} />
        <Route path="riders/:userId" element={<RiderProfilePage />} />
        <Route path="store-owners" element={<StoreOwnersPage />} />
        <Route path="store-owners/assign" element={<StoreAssignmentPage />} />
        <Route path="store-owners/:userId" element={<StoreOwnerProfilePage />} />
        <Route path="tracking" element={<LiveTrackingPage />} />
        <Route path="alerts" element={<AlertsPage />} />
        <Route path="reports" element={<ReportsPage />} />
        <Route path="requests" element={<RequestsPage />} />
        <Route path="people" element={<PeoplePage />} />
      </Route>
      <Route
        path="rider"
        element={
          <Suspense fallback={<Loading />}>
            <RiderApp />
          </Suspense>
        }
      >
        <Route index element={<RiderHome />} />
        <Route path="earnings" element={<EarningsPage />} />
      </Route>
      <Route element={<Shell />}>
        <Route index element={<HomePage />} />
        <Route path="search" element={<SearchPage />} />
        <Route path="r/:id" element={<RestaurantPage />} />
        <Route path="cart" element={<CartPage />} />
        <Route
          path="checkout"
          element={
            <RequireAuth>
              <CheckoutPage />
            </RequireAuth>
          }
        />
        <Route path="login" element={<LoginPage />} />
        <Route path="register" element={<RegisterPage />} />
        <Route path="profile" element={<ProfilePage />} />
        <Route
          path="orders"
          element={
            <RequireAuth>
              <OrdersPage />
            </RequireAuth>
          }
        />
        <Route
          path="orders/:id"
          element={
            <RequireAuth>
              <OrderPage />
            </RequireAuth>
          }
        />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  )
}
