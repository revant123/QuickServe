import { Component, type ErrorInfo, type ReactNode } from 'react'
import { useLocation } from 'react-router'

const RELOADED = 'qs:reloaded-for-chunk'

/** A page's code file is gone: the site was redeployed while this tab was open,
 * so the old hashed file names no longer exist on the server. */
export function isChunkError(error: unknown): boolean {
  const text = error instanceof Error ? `${error.name} ${error.message}` : String(error)
  return /dynamically imported module|Importing a module script failed|Failed to fetch dynamically|ChunkLoadError|Loading chunk/i.test(text)
}

interface Props {
  children: ReactNode
  /** Changing it (the URL) clears the error, so the back button and links still work. */
  resetKey?: string
}

interface State {
  error: unknown
}

/**
 * Catches a crash anywhere below it. Without one, React removes the whole page
 * on any uncaught render error and the visitor sees a blank screen.
 * React only offers this as a class component (componentDidCatch).
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: unknown): State {
    return { error }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('Page crashed', error, info.componentStack)
    // A new release: reloading fetches the new file names. Only once, so a real
    // bug can't cause a reload loop.
    try {
      if (isChunkError(error) && !sessionStorage.getItem(RELOADED)) {
        sessionStorage.setItem(RELOADED, '1')
        window.location.reload()
      }
    } catch {
      /* storage blocked: show the message instead */
    }
  }

  componentDidUpdate(prev: Props) {
    if (this.state.error && prev.resetKey !== this.props.resetKey) this.setState({ error: null })
  }

  render() {
    if (!this.state.error) return this.props.children
    const chunk = isChunkError(this.state.error)
    return (
      <main className="crash" role="alert">
        <h1>{chunk ? 'QuickServe was just updated' : 'Something went wrong on this page'}</h1>
        <p className="muted">{chunk ? 'Reload to get the latest version.' : 'Reloading usually fixes it. If it keeps happening, go back to the home page.'}</p>
        <button type="button" className="btn" onClick={() => window.location.reload()}>
          Reload
        </button>
        <a href="/" className="btn ghost">
          Home
        </a>
      </main>
    )
  }
}

/** The boundary for the routed pages: it resets when the URL changes. */
export function RouteErrorBoundary({ children }: { children: ReactNode }) {
  const { pathname } = useLocation()
  return <ErrorBoundary resetKey={pathname}>{children}</ErrorBoundary>
}

/** A page loaded fine: a later chunk error may reload again. */
export function clearChunkReloadFlag() {
  try {
    sessionStorage.removeItem(RELOADED)
  } catch {
    /* ignore */
  }
}
