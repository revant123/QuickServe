/**
 * Grey placeholders shaped like the content that's loading. The label is for
 * screen readers (role="status"), so they hear what the old spinner said.
 */
export function CardSkeletons({ count = 3, label }: { count?: number; label: string }) {
  return (
    <div role="status" className="skeletons">
      <span className="visually-hidden">{label}…</span>
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="skeleton-card" aria-hidden="true">
          <div className="skeleton skeleton-picture" />
          <div className="skeleton-body">
            <div className="skeleton skeleton-line wide" />
            <div className="skeleton skeleton-line" />
          </div>
        </div>
      ))}
    </div>
  )
}

export function DishSkeletons({ count = 4, label }: { count?: number; label: string }) {
  return (
    <div role="status" className="skeletons">
      <span className="visually-hidden">{label}…</span>
      {Array.from({ length: count }, (_, i) => (
        <div key={i} className="skeleton-dish" aria-hidden="true">
          <div className="skeleton-body">
            <div className="skeleton skeleton-line wide" />
            <div className="skeleton skeleton-line short" />
            <div className="skeleton skeleton-line" />
          </div>
          <div className="skeleton skeleton-thumb" />
        </div>
      ))}
    </div>
  )
}
