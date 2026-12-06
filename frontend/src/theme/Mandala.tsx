/**
 * A traditional mandala in thin antique-gold line art, drawn from a few rings
 * of petals, dots and arcs. Decorative only (aria-hidden). Size and opacity
 * come from CSS; the slow turn lives in motion.css.
 */
const C = 100 // centre of the 200 x 200 viewBox

function ring(count: number, draw: (angle: number) => string): string {
  return Array.from({ length: count }, (_, i) => draw((360 / count) * i)).join('')
}

// A petal pointing up from the centre, between radii r1 and r2, w wide.
const petal = (r1: number, r2: number, w: number) =>
  `M${C},${C - r1} C${C + w},${C - (r1 + r2) / 2} ${C + w * 0.6},${C - r2 + 4} ${C},${C - r2} C${C - w * 0.6},${C - r2 + 4} ${C - w},${C - (r1 + r2) / 2} ${C},${C - r1}Z`

const PATHS = [
  ring(8, (a) => `<path transform="rotate(${a} ${C} ${C})" d="${petal(6, 26, 7)}"/>`),
  ring(16, (a) => `<path transform="rotate(${a + 11.25} ${C} ${C})" d="${petal(24, 50, 8)}"/>`),
  ring(16, (a) => `<path transform="rotate(${a} ${C} ${C})" d="${petal(46, 74, 9)}"/>`),
  ring(32, (a) => `<path transform="rotate(${a + 5.625} ${C} ${C})" d="${petal(74, 92, 4)}"/>`),
  ring(32, (a) => `<circle transform="rotate(${a} ${C} ${C})" cx="${C}" cy="${C - 95}" r="1.3"/>`),
].join('')

export function Mandala({ className = '' }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      focusable="false"
      viewBox="0 0 200 200"
      className={`mandala ${className}`.trim()}
      fill="none"
      stroke="currentColor"
      strokeWidth="0.6"
    >
      <circle cx={C} cy={C} r="4" />
      <circle cx={C} cy={C} r="24" />
      <circle cx={C} cy={C} r="46" strokeDasharray="1.5 2.5" />
      <circle cx={C} cy={C} r="74" />
      <circle cx={C} cy={C} r="98" strokeDasharray="0.5 3" />
      {/* Built from constants above, never from user input. */}
      <g dangerouslySetInnerHTML={{ __html: PATHS }} />
    </svg>
  )
}
