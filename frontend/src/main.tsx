import '@fontsource/mukta/400.css'
import '@fontsource/mukta/500.css'
import '@fontsource/mukta/700.css'
import '@fontsource/rozha-one/400.css'
import './styles/theme.css'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router'
import { App } from './App'
import { ApiError } from './api/client'
import { AuthProvider } from './auth/AuthProvider'
import { CartProvider } from './cart/CartProvider'
import { clearChunkReloadFlag, RouteErrorBoundary } from './components/ErrorBoundary'
import { LocationProvider } from './location/location'

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // Retry network blips and 5xx once; a 4xx won't get better by asking again.
      retry: (failures, error) => failures < 1 && !(error instanceof ApiError && error.status < 500),
      refetchOnWindowFocus: true,
    },
  },
})

// Allow another "new release" reload once this one has been up a while (not at
// once: if the reloaded page fails too, it must not reload forever).
setTimeout(clearChunkReloadFlag, 15000)

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AuthProvider>
          <LocationProvider>
            <CartProvider>
              <RouteErrorBoundary>
                <App />
              </RouteErrorBoundary>
            </CartProvider>
          </LocationProvider>
        </AuthProvider>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
)
