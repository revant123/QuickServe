import '@testing-library/jest-dom/vitest'

// jsdom has <dialog> but not its methods (yet). A minimal stand-in: open and
// close toggle the `open` attribute, which is what makes it visible.
if (!HTMLDialogElement.prototype.showModal) {
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function close(this: HTMLDialogElement) {
    this.open = false
  }
}

// jsdom has no matchMedia, IntersectionObserver or ResizeObserver; the animated components
// (src/components/reactbits) use both. Stand-ins: no media query matches
// (so motion is "allowed"), and nothing ever scrolls into view.
if (!window.matchMedia) {
  window.matchMedia = (query: string) =>
    ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    }) as MediaQueryList
}

if (typeof window.IntersectionObserver === 'undefined') {
  class NoIntersection {
    readonly root = null
    readonly rootMargin = '0px'
    readonly thresholds = [0]
    observe() {}
    unobserve() {}
    disconnect() {}
    takeRecords() {
      return []
    }
  }
  Object.defineProperty(window, 'IntersectionObserver', { value: NoIntersection, writable: true, configurable: true })
}

// Nor ResizeObserver (StarBorder and HoldButton measure themselves with it).
if (typeof window.ResizeObserver === 'undefined') {
  class NoResize {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  Object.defineProperty(window, 'ResizeObserver', { value: NoResize, writable: true, configurable: true })
}
