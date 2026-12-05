import { useState } from 'react'
import HoldButton from '../reactbits/HoldButton'
import { PALETTE } from './palette'
import './partner.css'

// Partner screens only. Import this file by path, not from './index'.

const HOLD_MS = 800

/**
 * A button you press and hold (mouse, touch, or Space/Enter) to run onHold. A
 * quick tap does nothing except say so, so a stray tap can't start a
 * destructive step. Use it to OPEN a confirmation, not to replace one.
 */
export function HoldToConfirm({ label, onHold, disabled }: { label: string; onHold: () => void; disabled?: boolean }) {
  const [nudged, setNudged] = useState(false)
  return (
    <span className="qs-hold">
      <HoldButton
        className="qs-hold-button"
        holdTime={HOLD_MS}
        releaseTime={180}
        resetAfter={500}
        backgroundColor={PALETTE.ivory}
        fillColor={PALETTE.danger}
        textColor={PALETTE.danger}
        fillTextColor={PALETTE.ivory}
        radius={10}
        wave={false}
        glow={false}
        disabled={disabled}
        onTap={() => setNudged(true)}
        onHold={() => {
          setNudged(false)
          onHold()
        }}
      >
        {label}
      </HoldButton>
      <span className="qs-hold-nudge small" role="status">
        {nudged ? 'Keep holding to open it' : ''}
      </span>
    </span>
  )
}
