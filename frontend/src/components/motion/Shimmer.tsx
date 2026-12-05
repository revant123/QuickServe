import { lazy, Suspense } from 'react'
import { PALETTE } from './palette'

// Loaded after the first screen; until then the label shows plain, same colour.
const ShinyText = lazy(() => import('../reactbits/ShinyText'))

/** One slow sheen across a short label (the hero's eyebrow) the first time it's seen. */
export function Shimmer({ text, color = PALETTE.goldLight }: { text: string; color?: string }) {
  return (
    <Suspense fallback={<span style={{ color }}>{text}</span>}>
      <ShinyText text={text} color={color} shineColor={PALETTE.ivory} speed={3.2} delay={0.9} shineWidth={40} trigger="view" />
    </Suspense>
  )
}
