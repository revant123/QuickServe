import type { ReactNode } from 'react'
import Magnet from '../reactbits/Magnet'

/**
 * A call-to-action that leans gently toward the mouse (React Bits Magnet).
 * Mouse only in practice; touch and keyboard users get the normal button, and
 * it stays put with reduced motion.
 */
export function Magnetic({ children }: { children: ReactNode }) {
  return (
    <Magnet padding={40} magnetStrength={4} maxOffset={8} wrapperClassName="qs-magnet">
      {children}
    </Magnet>
  )
}
