import { Fragment } from 'react'

/**
 * A headline whose words rise in one after another, once, when the page opens.
 * CSS only (motion.css). The words stay real text, so screen readers and
 * search read the plain sentence; with reduced motion they just appear.
 */
export function RevealWords({ text }: { text: string }) {
  return (
    <span className="reveal-words">
      {text.split(' ').map((word, i) => (
        // The space sits between the words (not inside them), so the line can still wrap.
        <Fragment key={i}>
          {i > 0 && ' '}
          <span className="reveal-word" style={{ animationDelay: `${120 + i * 70}ms` }}>
            {word}
          </span>
        </Fragment>
      ))}
    </span>
  )
}
