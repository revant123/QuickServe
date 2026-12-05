import LatticeLoader from '../reactbits/LatticeLoader'

// Lazy-loaded (see ai/AssistantPanel.tsx). The colours come in as props, not
// from palette.ts, so this chunk shares no module with the first-load bundle.
export function ThinkingLoader({ label, colors }: { label: string; colors: { work: string; done: string; error: string } }) {
  return <LatticeLoader label={label} color={colors.work} doneColor={colors.done} errorColor={colors.error} fontSize={14} showTimer={false} />
}
