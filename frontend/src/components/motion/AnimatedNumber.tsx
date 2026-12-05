import { lazy, Suspense } from 'react'

// Loaded after the first screen; until then the number shows as plain text.
const Counter = lazy(() => import('../reactbits/Counter'))

// Same rule as rupees() in lib/money.ts: ₹450 for whole amounts, ₹450.50 otherwise.
const RUPEES_WHOLE: Intl.NumberFormatOptions = { style: 'currency', currency: 'INR', maximumFractionDigits: 0 }
const RUPEES_PAISE: Intl.NumberFormatOptions = { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 }

/**
 * A number whose digits roll to each new value. Screen readers and tests get
 * the plain value (Counter keeps it in visually hidden text). It shows the
 * value it's given: the caller computes it, this only animates it.
 */
export function AnimatedNumber({ value, rupees = false }: { value: number; rupees?: boolean }) {
  const format = rupees ? (Number.isInteger(value) ? RUPEES_WHOLE : RUPEES_PAISE) : undefined
  return (
    <Suspense fallback={<span>{new Intl.NumberFormat('en-IN', format).format(value)}</span>}>
      <Counter
        value={value}
        locale="en-IN"
        format={format}
        fontSize="1em"
        fontWeight="inherit"
        textColor="inherit"
        fade={0}
        duration={0.45}
        bounce={0.1}
        motionBlur={false}
        tabular
      />
    </Suspense>
  )
}
