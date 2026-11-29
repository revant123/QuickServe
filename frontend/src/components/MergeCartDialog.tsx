import { useEffect, useRef } from 'react'

/**
 * Shown after logging in when the cart you built as a guest and your saved cart
 * come from different restaurants. An order comes from one kitchen, so one of
 * them has to go, and the customer decides which. Nothing is lost until then.
 */
export function MergeCartDialog({
  open,
  saved,
  guest,
  onKeepSaved,
  onUseGuest,
}: {
  open: boolean
  saved: string
  guest: string
  onKeepSaved: () => void
  onUseGuest: () => void
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const d = ref.current
    if (!d) return
    if (open && !d.open) d.showModal?.()
    if (!open && d.open) d.close()
  }, [open])
  return (
    // Escape keeps the saved cart: the safe choice, and the one nothing changes for.
    <dialog ref={ref} className="sheet" aria-labelledby="merge-title" onCancel={onKeepSaved}>
      <h2 id="merge-title">Which cart do you want?</h2>
      <p>
        You have a saved cart from <strong>{saved}</strong>, and you just picked dishes from <strong>{guest}</strong>. An order comes
        from one restaurant, so keep one of them.
      </p>
      <div className="row">
        <button type="button" className="btn ghost" onClick={onKeepSaved}>
          Keep {saved}
        </button>
        <button type="button" className="btn" onClick={onUseGuest}>
          Use {guest}
        </button>
      </div>
    </dialog>
  )
}
