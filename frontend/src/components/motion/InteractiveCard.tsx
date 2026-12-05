import type { ReactNode } from 'react'
import SpotlightCard from '../reactbits/SpotlightCard'
import { PALETTE } from './palette'

/**
 * A soft gold glow that follows the mouse across a card. Nothing happens on
 * touch screens or with reduced motion. It adds no padding, background or
 * border: the card inside keeps its own look.
 */
export function InteractiveCard({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <SpotlightCard
      className={`qs-spot ${className}`.trim()}
      theme="light"
      spotlightColor={PALETTE.gold}
      intensity={0.12}
      spotlightSize={220}
      borderGlow={0.5}
      proximity={40}
      flare={false}
    >
      {children}
    </SpotlightCard>
  )
}
