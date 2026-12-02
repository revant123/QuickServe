import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Link, Route, Routes } from 'react-router'
import { ErrorBoundary, isChunkError, RouteErrorBoundary } from './ErrorBoundary'

function Boom({ error }: { error: Error }): never {
  throw error
}

describe('ErrorBoundary', () => {
  beforeEach(() => {
    vi.spyOn(console, 'error').mockImplementation(() => {}) // React logs caught errors too
    sessionStorage.clear()
  })
  afterEach(() => vi.restoreAllMocks())

  it('shows a message with a reload button instead of a blank page', () => {
    render(
      <ErrorBoundary>
        <Boom error={new TypeError("Cannot read properties of undefined (reading 'toLowerCase')")} />
      </ErrorBoundary>,
    )
    expect(screen.getByRole('alert')).toHaveTextContent('Something went wrong on this page')
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Home' })).toHaveAttribute('href', '/')
  })

  it('recognises a missing code file after a new release, and reloads only once', () => {
    expect(isChunkError(new TypeError('Failed to fetch dynamically imported module: /assets/CartPage-abc.js'))).toBe(true)
    expect(isChunkError(new TypeError('x is undefined'))).toBe(false)

    const reload = vi.fn()
    vi.spyOn(window, 'location', 'get').mockReturnValue({
      ...window.location,
      reload,
    })
    const chunk = new TypeError('Failed to fetch dynamically imported module: /assets/CartPage-abc.js')
    const { unmount } = render(
      <ErrorBoundary>
        <Boom error={chunk} />
      </ErrorBoundary>,
    )
    expect(reload).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('alert')).toHaveTextContent('QuickServe was just updated')
    unmount()
    render(
      <ErrorBoundary>
        <Boom error={chunk} />
      </ErrorBoundary>,
    )
    expect(reload).toHaveBeenCalledTimes(1) // no reload loop
  })

  it('clears the error when the visitor goes to another page', async () => {
    render(
      <MemoryRouter initialEntries={['/broken']}>
        <Link to="/fine">elsewhere</Link>
        <RouteErrorBoundary>
          <Routes>
            <Route path="/broken" element={<Boom error={new Error('bad page')} />} />
            <Route path="/fine" element={<p>All good</p>} />
          </Routes>
        </RouteErrorBoundary>
      </MemoryRouter>,
    )
    expect(screen.getByRole('alert')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('link', { name: 'elsewhere' }))
    expect(await screen.findByText('All good')).toBeInTheDocument()
  })
})
