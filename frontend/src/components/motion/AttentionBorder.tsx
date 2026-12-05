import type { ReactNode } from 'react'
import StarBorder from '../reactbits/StarBorder'
import { PALETTE } from './palette'
import './partner.css'

// Partner screens only. Import this file by path, not from './index': the
// first-load bundle imports the index, and would then carry this too.

/**
 * A single star that travels round the edge of something that needs action
 * now, e.g. a new order waiting to be accepted. The element inside keeps its
 * own border and look; with reduced motion the star stays still.
 */
export function AttentionBorder({ children }: { children: ReactNode }) {
  return (
    <StarBorder
      as="div"
      className="qs-attention"
      theme="light"
      color={PALETTE.danger}
      trailColor={PALETTE.gold}
      borderColor="transparent"
      backgroundColor="transparent"
      radius={12}
      thickness={2}
      stars={1}
      duration={5}
      glow={0.4}
      sparkle={false}
      hover="none"
      clickPulse={false}
    >
      {children}
    </StarBorder>
  )
}
