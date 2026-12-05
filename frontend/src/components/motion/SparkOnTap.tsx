import type { CSSProperties, ReactNode } from 'react'
import ClickSpark from '../reactbits/ClickSpark'
import { PALETTE } from './palette'

/**
 * A small burst of gold sparks where the user taps. Purely visual: it only
 * listens (it never stops or delays the click), skips disabled buttons and
 * anything marked data-no-spark, and stays one quiet ring with reduced motion.
 */
export function SparkOnTap({
  children,
  className,
  style,
  disabled,
}: {
  children: ReactNode
  className?: string
  style?: CSSProperties
  disabled?: boolean
}) {
  return (
    <ClickSpark
      sparkColor={[PALETTE.gold, PALETTE.goldLight]}
      sparkCount={8}
      sparkSize={8}
      sparkRadius={22}
      duration={380}
      disabled={disabled}
      className={className}
      style={{ display: 'block', width: 'auto', height: 'auto', ...style }}
    >
      {children}
    </ClickSpark>
  )
}
